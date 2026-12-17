"""AX.25 Layer 2: Adressen, Frames, Steuerfelder.

Die Implementierung deckt den Teil ab, den gnos-ng fuer verbindungsorientierte
Chat-Sessions und UI-Beacons braucht:

* Addressen mit SSID und C-Bit
* UI, SABM, DISC, UA, DM, RR, RNR, REJ und I-Frames
* PID (0xCC = IP, 0xF0 = keine Layer 3)

Sie ist absichtlich klein und ohne Digipeater-Routing gehalten; Mercury
arbeitet Punkt-zu-Punkt. Digipeater-Adressen werden geparst und wieder
ausgegeben, aber nicht aktiv benutzt.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Optional

# Steuerfeld-Basiswerte (ohne P/F-Bit 0x10)
CTRL_UI = 0x03
CTRL_SABM = 0x2F
CTRL_DISC = 0x43
CTRL_UA = 0x63
CTRL_DM = 0x0F
CTRL_FRMR = 0x87
CTRL_RR = 0x01
CTRL_RNR = 0x05
CTRL_REJ = 0x09
CTRL_XID = 0xAF
CTRL_TEST = 0xE3

PF = 0x10

PID_IP = 0xCC
PID_ARP = 0xCD
PID_NETROM = 0xCF
# Mail ueber AX.25 laeuft immer ueber <Grundrufzeichen>-7: jede Station ruft
# dort und nimmt dort an (Vorgabe Betreiber 30.11.2026, nicht einstellbar).
SMTP_SSID = 7

PID_NO_L3 = 0xF0
PID_SEG = 0x08

_PID_NAMES = {
    PID_IP: "IP",
    PID_ARP: "ARP",
    PID_NETROM: "NETROM",
    PID_NO_L3: "NO-L3",
    PID_SEG: "SEG",
}


# AX.25 2.2 verschiebt jedes Adresszeichen um 1 Bit nach links; ein
# aufgefuelltes Leerzeichen wird damit zu 0x40.  Nach dem Zurueckschieben
# duerfen nur diese Zeichen in einem Rufzeichen stehen.
_CALL_BYTES = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ")

# Nutzlast einer Monitorzeile: rund 200 Zeichen reichen fuer eine Zeile.
MONITOR_TEXT_LIMIT = 200

# Groesstes Info-Feld eines Datenrahmens auf UKW-AX.25.  Direwolf sendet mit
# FX.25 (RS 255,239); das schuetzt nur Rahmen, deren bitgestopfter Rahmen
# inkl. Flags in 239 Byte passt.  Binaerbloecke (GNOS/1 ... BIN) begrenzen
# Kopf + Nutzdaten deshalb auf hoechstens 200 Byte, damit der ganze Rahmen
# mit FEC hinausgeht.  Der Empfaenger nimmt weiter jede Blockgroesse an.
MAX_FRAME_INFO = 200


def _mask_call(call: str) -> bytes:
    raw = call.upper().encode("ascii", "replace")
    if len(raw) > 6:
        raw = raw[:6]
    return raw.ljust(6, b" ")


def _shift_call(raw: bytes) -> bytes:
    """Standardform: Adresszeichen um 1 Bit nach links (0x20 -> 0x40)."""
    return bytes((b << 1) & 0xFF for b in raw)


def _unshift_call(raw: bytes) -> bytes:
    """Zurueck aus der Standardform (0x40 -> 0x20)."""
    return bytes(b >> 1 for b in raw)


def _is_shifted_address(raw: bytes) -> bool:
    """Erkennt die Standardform gegenueber der alten unverschobenen gnos-Form.

    Standard, wenn mindestens ein Zeichenbyte >= 0x80 ist oder wenn alle
    sechs Bytes gerade sind und verschoben nur A-Z, 0-9 und Leerzeichen
    ergeben.  Sonst stammt der Frame von einem unveraenderten gnos-ng
    (0.22.x), das die Adressen unverschoben sendet.
    """
    if any(b >= 0x80 for b in raw):
        return True
    if not all(b % 2 == 0 for b in raw):
        return False
    return all((b >> 1) in _CALL_BYTES for b in raw)


def sanitize_text(text: str, limit: int = 0) -> str:
    """Nicht druckbare Zeichen fuer Monitor/Chat entschaerfen.

    ``\\r`` und ``\\n`` werden wie bisher als Text ``\\r``/``\\n`` gezeigt,
    alle uebrigen Steuerzeichen (``\\x7f`` bis ``\\x9f``) als ``\\xNN``.  Damit
    kann ein binaerer I-Frame die curses-Oberflaeche nicht mehr mit einem
    NUL-Zeichen abstuerzen.  ``limit`` schneidet das Ergebnis mit ``…`` ab
    (0 = aus).
    """
    out = []
    for ch in text:
        if ch == "\r":
            out.append("\\r")
        elif ch == "\n":
            out.append("\\n")
        elif ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F:
            out.append(f"\\x{ord(ch):02x}")
        else:
            out.append(ch)
    clean = "".join(out)
    if limit and len(clean) > limit:
        clean = clean[: max(0, limit - 1)] + "…"
    return clean


def parse_call(text: str, ssid: int | None = None) -> "Address":
    text = text.strip().upper()
    if "-" in text:
        base, _, tail = text.partition("-")
        try:
            ssid = int(tail)
        except ValueError as exc:
            raise ValueError(f"Invalid SSID in {text!r}") from exc
    else:
        base = text
    if not base or len(base) > 6:
        raise ValueError(f"Invalid callsign: {text!r}")
    if ssid is None:
        ssid = 0
    if not 0 <= ssid <= 15:
        raise ValueError(f"SSID outside 0..15: {ssid}")
    return Address(base, ssid)


@dataclass
class Address:
    call: str
    ssid: int = 0
    c_bit: bool = False

    def __post_init__(self) -> None:
        self.call = self.call.upper().strip()
        if len(self.call) > 6:
            raise ValueError(f"Callsign too long: {self.call}")
        if not 0 <= self.ssid <= 15:
            raise ValueError(f"SSID outside 0..15: {self.ssid}")

    @property
    def base(self) -> str:
        return self.call

    def __str__(self) -> str:
        return f"{self.call}-{self.ssid}" if self.ssid else self.call

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Address):
            return NotImplemented
        return self.call == other.call and self.ssid == other.ssid

    def __hash__(self) -> int:
        return hash((self.call, self.ssid))

    def same_station(self, other: "Address") -> bool:
        """Vergleich ohne SSID (fuer MHeard und Zielstationen)."""
        return self.call == other.call

    def encode(self, last: bool, legacy: bool = False) -> bytes:
        """Adressfeld kodieren.

        ``legacy=False`` (Standard) erzeugt die AX.25-2.2-Form mit um 1 Bit
        verschobenen Zeichen.  ``legacy=True`` erzeugt die alte unverschobene
        gnos-Form; die braucht nur der Mercury-Broadcastkanal, damit
        unveraenderte gnos-ng-Stationen (0.22.x) Baken weiter lesen.
        """
        raw = _mask_call(self.call)
        if not legacy:
            raw = _shift_call(raw)
        ssid_byte = 0x60 | ((self.ssid & 0x0F) << 1)
        if last:
            ssid_byte |= 0x01
        if self.c_bit:
            ssid_byte |= 0x80
        return raw + bytes([ssid_byte])

    @classmethod
    def decode(cls, raw: bytes, last: bool) -> "Address":
        if len(raw) != 7:
            raise ValueError("AX.25 address must be 7 bytes")
        callsign = raw[:6]
        if _is_shifted_address(callsign):
            text = _unshift_call(callsign).decode("ascii", "replace")
        else:
            # Alte gnos-Form (unverschoben), z. B. eine Bake von 0.22.x
            # ueber den Mercury-Broadcastkanal.
            text = callsign.decode("ascii", "replace")
        call = text.replace("\x00", " ").strip()
        ssid = (raw[6] >> 1) & 0x0F
        # Das Extension-Bit ist in raw[6]&1; der Aufrufer hat es schon geprueft.
        return cls(call=call, ssid=ssid, c_bit=bool(raw[6] & 0x80))


@dataclass
class Frame:
    dst: Address
    src: Address
    control: int
    pid: Optional[int] = None
    info: bytes = b""
    digis: list[Address] = field(default_factory=list)

    # -- Klassifikation ------------------------------------------------
    @property
    def type(self) -> str:
        c = self.control
        if (c & 0x01) == 0:
            return "I"
        # Ueberwachungsframes (RR/RNR/REJ) tragen N(R) in den oberen Bits.
        # Nur die unteren vier Bit identifizieren den Typ.
        if (c & 0x03) == 0x01:
            return {CTRL_RR: "RR", CTRL_RNR: "RNR", CTRL_REJ: "REJ"}.get(
                c & 0x0F, f"0x{c & 0x0F:02X}"
            )
        base = c & ~PF
        return {
            CTRL_UI: "UI",
            CTRL_SABM: "SABM",
            CTRL_DISC: "DISC",
            CTRL_UA: "UA",
            CTRL_DM: "DM",
            CTRL_FRMR: "FRMR",
            CTRL_XID: "XID",
            CTRL_TEST: "TEST",
        }.get(base, f"0x{base:02X}")

    @property
    def poll(self) -> bool:
        return bool(self.control & PF)

    @property
    def cr(self) -> str:
        """Command/Response-Klasse aus den C-Bits von Ziel- und Quell-SSID.

        AX.25 2.2 (Figure 6.1): Command -> Ziel C=1/Quelle C=0,
        Response -> Ziel C=0/Quelle C=1.  Sind beide gleich (0/0 oder 1/1),
        stammt der Frame von einer aelteren Version (v1); Command/Response
        ist dann unbekannt.
        """
        if self.dst.c_bit and not self.src.c_bit:
            return "command"
        if not self.dst.c_bit and self.src.c_bit:
            return "response"
        return "v1"

    @property
    def is_command(self) -> bool:
        return self.cr == "command"

    @property
    def is_response(self) -> bool:
        return self.cr == "response"

    @property
    def ns(self) -> int:
        return (self.control >> 1) & 0x07

    @property
    def nr(self) -> int:
        return (self.control >> 5) & 0x07

    @property
    def pid_name(self) -> str:
        if self.pid is None:
            return ""
        return _PID_NAMES.get(self.pid, f"0x{self.pid:02X}")

    def text(self, limit: int = 120) -> str:
        try:
            s = self.info.decode("utf-8", "replace")
        except Exception:
            s = repr(self.info)
        return sanitize_text(s, limit)

    def describe(self, limit: int = 120) -> str:
        t = self.type
        extra = ""
        if t == "I":
            extra = f" N(S)={self.ns} N(R)={self.nr} {self.pid_name}"
        elif t in ("RR", "RNR", "REJ"):
            extra = f" N(R)={self.nr}"
        elif t == "UI":
            extra = f" {self.pid_name}"
        if self.poll:
            if self.cr == "command":
                pf = " P"
            elif self.cr == "response":
                pf = " F"
            else:
                pf = " P/F"
        else:
            pf = ""
        route = f"{self.src}>{self.dst}"
        if self.digis:
            route += " via " + ",".join(str(d) for d in self.digis)
        info = f" : {self.text(limit)}" if self.info else ""
        return f"{route} {t}{pf}{extra}{info}"

    # -- Serialisierung ------------------------------------------------
    def to_bytes(self, legacy: bool = False) -> bytes:
        """Frame als AX.25-Bytes.

        ``legacy=True`` schreibt die alte unverschobene Adressform; das ist
        nur fuer den Mercury-Broadcastkanal gedacht (siehe
        ``Address.encode``).  Alles andere sendet standardkonform.
        """
        if len(self.dst.call) > 6 or len(self.src.call) > 6:
            raise ValueError("AX.25 callsign max. 6 characters")
        out = bytearray()
        chain = [self.dst, self.src, *self.digis]
        for i, addr in enumerate(chain):
            out += addr.encode(i == len(chain) - 1, legacy=legacy)
        out += bytes([self.control])
        if self.pid is not None:
            out += bytes([self.pid])
        out += self.info
        return bytes(out)

    @classmethod
    def from_bytes(cls, raw: bytes) -> "Frame":
        if len(raw) < 15:
            raise ValueError(f"AX.25 frame too short ({len(raw)} Byte)")
        pos = 0
        addresses: list[Address] = []
        last = False
        while not last:
            if pos + 7 > len(raw):
                raise ValueError("AX.25 address field incomplete")
            chunk = raw[pos : pos + 7]
            last = bool(chunk[6] & 0x01)
            addresses.append(Address.decode(chunk, last))
            pos += 7
            if len(addresses) > 10:
                raise ValueError("Too many AX.25 addresses")
        if len(addresses) < 2:
            raise ValueError("AX.25 frame without source/destination")
        dst, src = addresses[0], addresses[1]
        digis = addresses[2:]
        if pos >= len(raw):
            raise ValueError("AX.25 frame without control field")
        control = raw[pos]
        pos += 1
        pid: Optional[int] = None
        info = b""
        is_i = (control & 0x01) == 0
        is_ui = (control & ~PF) == CTRL_UI
        if is_i or is_ui:
            if pos >= len(raw):
                raise ValueError("AX.25 I/UI frame without PID")
            pid = raw[pos]
            pos += 1
            info = raw[pos:]
        else:
            info = raw[pos:]
        return cls(dst=dst, src=src, control=control, pid=pid, info=info, digis=digis)


# ---------------------------------------------------------------------------
# Kodierung
# ---------------------------------------------------------------------------

def encode(frame: Frame, legacy: bool = False) -> bytes:
    """Kurzform fuer ``Frame.to_bytes(legacy=...)``."""
    return frame.to_bytes(legacy=legacy)


# ---------------------------------------------------------------------------
# Konstruktoren
# ---------------------------------------------------------------------------

def ui(src: Address, dst: Address, info: bytes = b"", pid: int = PID_NO_L3,
       digis: Optional[Iterable[Address]] = None) -> Frame:
    d = Address(dst.call, dst.ssid, c_bit=True)
    s = Address(src.call, src.ssid, c_bit=False)
    return Frame(dst=d, src=s, control=CTRL_UI, pid=pid, info=info,
                 digis=list(digis or []))


def sabm(src: Address, dst: Address, poll: bool = True) -> Frame:
    d = Address(dst.call, dst.ssid, c_bit=True)
    s = Address(src.call, src.ssid, c_bit=False)
    return Frame(dst=d, src=s, control=CTRL_SABM | (PF if poll else 0))


def ua(src: Address, dst: Address, final: bool = True) -> Frame:
    d = Address(dst.call, dst.ssid, c_bit=False)
    s = Address(src.call, src.ssid, c_bit=True)
    return Frame(dst=d, src=s, control=CTRL_UA | (PF if final else 0))


def dm(src: Address, dst: Address, final: bool = True) -> Frame:
    d = Address(dst.call, dst.ssid, c_bit=False)
    s = Address(src.call, src.ssid, c_bit=True)
    return Frame(dst=d, src=s, control=CTRL_DM | (PF if final else 0))


def disc(src: Address, dst: Address, poll: bool = True) -> Frame:
    d = Address(dst.call, dst.ssid, c_bit=True)
    s = Address(src.call, src.ssid, c_bit=False)
    return Frame(dst=d, src=s, control=CTRL_DISC | (PF if poll else 0))


def rr(src: Address, dst: Address, nr: int, final: bool = False,
       command: bool = True) -> Frame:
    d = Address(dst.call, dst.ssid, c_bit=command)
    s = Address(src.call, src.ssid, c_bit=not command)
    return Frame(dst=d, src=s, control=CTRL_RR | ((nr & 7) << 5) | (PF if final else 0))


def rnr(src: Address, dst: Address, nr: int, final: bool = False,
        command: bool = True) -> Frame:
    d = Address(dst.call, dst.ssid, c_bit=command)
    s = Address(src.call, src.ssid, c_bit=not command)
    return Frame(dst=d, src=s, control=CTRL_RNR | ((nr & 7) << 5) | (PF if final else 0))


def rej(src: Address, dst: Address, nr: int, final: bool = False,
        command: bool = True) -> Frame:
    d = Address(dst.call, dst.ssid, c_bit=command)
    s = Address(src.call, src.ssid, c_bit=not command)
    return Frame(dst=d, src=s, control=CTRL_REJ | ((nr & 7) << 5) | (PF if final else 0))


def iframe(src: Address, dst: Address, ns: int, nr: int, info: bytes,
           pid: int = PID_NO_L3, poll: bool = False) -> Frame:
    d = Address(dst.call, dst.ssid, c_bit=True)
    s = Address(src.call, src.ssid, c_bit=False)
    ctrl = ((ns & 7) << 1) | ((nr & 7) << 5) | (PF if poll else 0)
    return Frame(dst=d, src=s, control=ctrl, pid=pid, info=info)
