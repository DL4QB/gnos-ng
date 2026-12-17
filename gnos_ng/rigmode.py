"""Einmal beim Start bzw. im Setup: Funkgeraet per CAT umstellen.

Vorgabe Betreiber (27.11.2026, 10.12.2026): Beim Programmstart prueft gnos die
Frequenz.  Auf UKW/UHF wird immer FM-D mit dem breitesten Filter gesetzt
(auch wenn schon FM-D gewaehlt ist, der Filter koennte schmal sein); auf
Kurzwelle bleibt alles wie es ist.  Im laufenden Betrieb wird nie geschaltet,
der Benutzer darf also z. B. auf SSB gehen.

Nur das Setup stellt auch Kurzwelle um: unter 30 MHz immer USB-D mit einem
Filter von mindestens 3 kHz (``prepare(..., hf=True)`` bzw. ``--hf``).  Beim
reinen HF-Setup wird kein FM-D gesetzt, auch wenn das Geraet auf UKW steht.

Drei Wege: rigctld (``rig = host:port``), direkt per Icom-CI-V ueber die
serielle Schnittstelle (``civ = COM1:19200:A2``) oder per Yaesu-CAT
(``civ = COM5:38400:yaesu``), beide fuer Windows ohne rigctld.
RTS/DTR bleiben aus (sie koennen die PTT schalten).
"""

from __future__ import annotations

import os
import time
from typing import Optional

from . import cat

VHF_BANDS = ((cat.VHF_MIN_HZ, cat.VHF_MAX_HZ), (cat.UHF_MIN_HZ, cat.UHF_MAX_HZ),
             (cat.SHF_MIN_HZ, cat.SHF_MAX_HZ))


def is_vhf(freq_hz: int) -> bool:
    return any(low <= freq_hz <= high for low, high in VHF_BANDS)


def is_hf(freq_hz: int) -> bool:
    """Kurzwelle: alles unter 30 MHz (Betreiber 10.12.2026)."""
    return 0 < freq_hz < cat.HF_MAX_HZ


# Adresswert fuer Yaesu-CAT (``civ = COM5:38400:yaesu``); Icom-Adressen 1..255
YAESU = 0

# CI-V-Filterbreite (Icom, Befehl 1A 03).  Der Index ist BCD: 00-09 =
# 50..500 Hz in 50er-Schritten, 10-40 = 600..3600 Hz in 100er-Schritten.
# 34 entspricht damit 3000 Hz (Vorgabe: auf KW mindestens 3 kHz).
FILTER_3000_HZ = 3000
FILTER_3000_INDEX = 0x34


def _bcd(byte: int) -> int:
    return (byte >> 4) * 10 + (byte & 0x0F)


def _filter_hz(index: int) -> Optional[int]:
    if 0 <= index <= 9:
        return (index + 1) * 50
    if 10 <= index <= 40:
        return 600 + (index - 10) * 100
    return None


def parse_civ(value: str) -> Optional[tuple[str, int, int]]:
    """``<Schnittstelle>:<Baud>:<Adresse hex|yaesu>`` -> Tupel; sonst ``None``.

    Bei ``yaesu`` ist die Adresse ``YAESU`` (0)."""
    parts = (value or "").strip().rsplit(":", 2)
    if len(parts) != 3 or not parts[0]:
        return None
    if parts[2].strip().lower() == "yaesu":
        try:
            baud = int(parts[1])
        except ValueError:
            return None
        return (parts[0], baud, YAESU) if baud > 0 else None
    try:
        baud, address = int(parts[1]), int(parts[2], 16)
    except ValueError:
        return None
    if baud <= 0 or not 0 < address < 256:
        return None
    return parts[0], baud, address


# -- serielle Schnittstelle (nur Standardbibliothek) ----------------------
class _PosixSerial:
    def __init__(self, name: str, baud: int) -> None:
        import termios

        self.fd = os.open(name, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            speed = getattr(termios, f"B{baud}")
            attrs = termios.tcgetattr(self.fd)
            attrs[0] = 0
            attrs[1] = 0
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attrs[3] = 0
            attrs[4] = attrs[5] = speed
            termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
            self._lines_off()
        except Exception:
            os.close(self.fd)
            raise

    def _lines_off(self) -> None:
        try:
            import fcntl
            import struct
            import termios

            bits = struct.pack("I", termios.TIOCM_DTR | termios.TIOCM_RTS)
            fcntl.ioctl(self.fd, termios.TIOCMBIC, bits)
        except (OSError, AttributeError):
            pass  # z. B. Pseudoterminal

    def write(self, data: bytes) -> None:
        os.write(self.fd, data)

    def read(self) -> bytes:
        try:
            return os.read(self.fd, 256)
        except BlockingIOError:
            return b""

    def close(self) -> None:
        os.close(self.fd)


class _WindowsSerial:
    def __init__(self, name: str, baud: int) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._wt = wintypes
        k = self._k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = wintypes.HANDLE
        handle = k.CreateFileW("\\\\.\\" + name, 0xC0000000, 0, None, 3, 0, None)
        if handle in (None, wintypes.HANDLE(-1).value):
            raise OSError(ctypes.get_last_error(), f"cannot open {name}")
        self.handle = wintypes.HANDLE(handle)

        class DCB(ctypes.Structure):
            _fields_ = [("DCBlength", wintypes.DWORD), ("BaudRate", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("wReserved", wintypes.WORD),
                        ("XonLim", wintypes.WORD), ("XoffLim", wintypes.WORD),
                        ("ByteSize", ctypes.c_byte), ("Parity", ctypes.c_byte),
                        ("StopBits", ctypes.c_byte), ("XonChar", ctypes.c_char),
                        ("XoffChar", ctypes.c_char), ("ErrorChar", ctypes.c_char),
                        ("EofChar", ctypes.c_char), ("EvtChar", ctypes.c_char),
                        ("wReserved1", wintypes.WORD)]

        class TIMEOUTS(ctypes.Structure):
            _fields_ = [(n, wintypes.DWORD) for n in
                        ("ReadInterval", "ReadMultiplier", "ReadConstant",
                         "WriteMultiplier", "WriteConstant")]

        dcb = DCB()
        dcb.DCBlength = ctypes.sizeof(DCB)
        k.GetCommState(self.handle, ctypes.byref(dcb))
        dcb.BaudRate = baud
        # fBinary; DTR und RTS aus
        dcb.flags = 1
        dcb.ByteSize, dcb.Parity, dcb.StopBits = 8, 0, 0
        if not k.SetCommState(self.handle, ctypes.byref(dcb)):
            self.close()
            raise OSError(ctypes.get_last_error(), f"cannot set up {name}")
        # sofort zurueckkehren, wenn nichts anliegt
        timeouts = TIMEOUTS(0xFFFFFFFF, 0, 0, 0, 500)
        k.SetCommTimeouts(self.handle, ctypes.byref(timeouts))

    def write(self, data: bytes) -> None:
        done = self._wt.DWORD(0)
        self._k.WriteFile(self.handle, data, len(data), self._ctypes.byref(done), None)

    def read(self) -> bytes:
        buf = self._ctypes.create_string_buffer(256)
        done = self._wt.DWORD(0)
        self._k.ReadFile(self.handle, buf, 256, self._ctypes.byref(done), None)
        return buf.raw[:done.value]

    def close(self) -> None:
        self._k.CloseHandle(self.handle)


def open_serial(name: str, baud: int):
    return (_WindowsSerial if os.name == "nt" else _PosixSerial)(name, baud)


class Civ:
    """Minimaler Icom-CI-V-Zugriff (Frequenz, Betriebsart, Datenmodus)."""

    def __init__(self, port, address: int, timeout: float = 0.6) -> None:
        self.port = port
        self.address = address
        self.timeout = timeout

    def command(self, payload: bytes) -> bytes:
        """Befehl senden; Antwortnutzdaten (ohne Kopf/FD) oder ``CatError``."""
        self.port.write(bytes([0xFE, 0xFE, self.address, 0xE0]) + payload + b"\xfd")
        head = bytes([0xFE, 0xFE, 0xE0, self.address])
        data = b""
        end = time.time() + self.timeout
        while time.time() < end:
            data += self.port.read()
            start = data.find(head)
            if start >= 0:
                stop = data.find(b"\xfd", start + 4)
                if stop >= 0:
                    reply = data[start + 4:stop]
                    if reply == b"\xfa":
                        raise cat.CatError("radio rejected the CI-V command")
                    return reply
            time.sleep(0.02)
        raise cat.CatError("no CI-V answer from the radio")

    def frequency(self) -> int:
        reply = self.command(b"\x03")
        if len(reply) < 6 or reply[0] != 0x03:
            raise cat.CatError("unexpected CI-V frequency reply")
        value = 0
        for byte in reversed(reply[1:6]):
            value = value * 100 + (byte >> 4) * 10 + (byte & 0x0F)
        return value

    def mode(self) -> str:
        """``FM``/``FM-D`` oder die rohe Modusnummer als Text."""
        reply = self.command(b"\x04")
        if len(reply) < 2 or reply[0] != 0x04:
            raise cat.CatError("unexpected CI-V mode reply")
        name = {0: "LSB", 1: "USB", 2: "AM", 3: "CW", 5: "FM"}.get(
            reply[1], f"mode {reply[1]:02X}")
        try:
            data = self.command(b"\x1a\x06")
            if len(data) >= 3 and data[2]:
                name += "-D"
        except cat.CatError:
            pass  # Geraet ohne Datenmodus
        return name

    def set_packet_fm(self) -> str:
        self.command(b"\x06\x05\x01")          # FM, Filter 1
        try:
            self.command(b"\x1a\x06\x01\x01")  # Datenmodus ein
        except cat.CatError:
            return "FM"
        return "FM-D"

    def set_hf_usb_data(self) -> str:
        """Kurzwelle: USB-D mit Filter >= 3 kHz.  Liefert die Filter-Notiz."""
        self.command(b"\x06\x01\x01")          # USB, Filter 1
        self.command(b"\x1a\x06\x01\x01")      # Datenmodus ein (FIL1)
        return self._ensure_wide_filter()

    def _ensure_wide_filter(self) -> str:
        """Filterbreite lesen (1A 03) und auf >= 3000 Hz anheben.

        Breitere Einstellungen bleiben; Fehler sind nicht fatal und melden
        dann "filter width not set"."""
        try:
            reply = self.command(b"\x1a\x03")
        except cat.CatError:
            return "filter width not set"
        if len(reply) < 3 or reply[0] != 0x1A or reply[1] != 0x03:
            return "filter width not set"
        width = _filter_hz(_bcd(reply[2]))
        if width is None:
            return "filter width not set"
        if width >= FILTER_3000_HZ:
            return f"filter {width} Hz"
        try:
            self.command(bytes([0x1A, 0x03, FILTER_3000_INDEX]))
        except cat.CatError:
            return "filter width not set"
        return "filter 3000 Hz"


# Yaesu-Betriebsarten (Befehl MD0)
YAESU_MODES = {"1": "LSB", "2": "USB", "3": "CW", "4": "FM", "5": "AM",
               "6": "RTTY-LSB", "7": "CW-R", "8": "DATA-LSB", "9": "RTTY-USB",
               "A": "FM-D", "B": "FM-N", "C": "DATA-USB", "D": "AM-N",
               "E": "C4FM"}

# Yaesu-Kennung (Antwort auf ID;) -> (Name, Hamlib-Modell)
YAESU_IDS = {"0570": ("FT-991", 1035), "0670": ("FT-991A", 1035),
             "0650": ("FT-891", 1036), "0800": ("FT-710", 1049),
             "0761": ("FTDX10", 1042), "0681": ("FTDX101D", 1040),
             "0682": ("FTDX101MP", 1044),
             "0244": ("FT-450D", 1016), "0310": ("FT-950", 1015),
             "0251": ("FT-2000", 1023), "0362": ("FTDX5000", 1022),
             "0583": ("FTDX1200", 1032), "0460": ("FTDX3000", 1034)}


class Yaesu:
    """Minimaler Yaesu-CAT-Zugriff (ASCII, Ende ``;``)."""

    def __init__(self, port, timeout: float = 0.6) -> None:
        self.port = port
        self.timeout = timeout

    def query(self, cmd: str) -> str:
        """``cmd`` (z. B. ``FA``) abfragen; Antworttext ohne Kopf und ``;``."""
        self.port.write(f"{cmd};".encode("ascii"))
        data = b""
        end = time.time() + self.timeout
        while time.time() < end:
            data += self.port.read()
            text = data.decode("ascii", "replace")
            start = text.find(cmd)
            if start >= 0:
                stop = text.find(";", start)
                if stop >= 0:
                    return text[start + len(cmd):stop]
            if "?;" in text:
                raise cat.CatError(f"radio rejected the CAT command {cmd}")
            time.sleep(0.02)
        raise cat.CatError("no CAT answer from the radio")

    def send(self, cmd: str) -> None:
        """Stellbefehl ohne Antwort (Yaesu bestaetigt nicht)."""
        self.port.write(f"{cmd};".encode("ascii"))
        time.sleep(0.1)

    def ident(self) -> str:
        return self.query("ID").strip()

    def frequency(self) -> int:
        text = self.query("FA").strip()
        if not text.isdigit():
            raise cat.CatError("unexpected CAT frequency reply")
        return int(text)

    def mode(self) -> str:
        code = self.query("MD0").strip().upper()
        return YAESU_MODES.get(code, f"mode {code}")

    def set_packet_fm(self) -> str:
        self.send("MD0A")                   # DATA-FM
        try:
            if self.mode() == "FM-D":
                self._narrow_off()
                return "FM-D"
        except cat.CatError:
            pass
        self.send("MD04")                   # Rueckfall: FM
        if self.mode() != "FM":
            raise cat.CatError("the radio refused FM")
        self._narrow_off()
        return "FM"

    def _narrow_off(self) -> None:
        """Schmalen Filter aus (breitester gilt); Fehler ignorieren."""
        try:
            self.send("NA00")
        except (OSError, cat.CatError):
            pass

    def set_hf_usb_data(self) -> str:
        """Kurzwelle: DATA-USB setzen und Narrow aus.  Die Filterbreite ist
        modellabhaengig; gemeldet wird nur der Hinweis, sie zu pruefen."""
        self.send("MD0C")                      # DATA-USB
        if self.mode() != "DATA-USB":
            raise cat.CatError("the radio refused DATA-USB")
        self._narrow_off()
        return "check that the filter is 3 kHz or wider"


def _via_civ(spec: str, hf: bool) -> Optional[tuple[int, str, Optional[str], str]]:
    parsed = parse_civ(spec)
    if parsed is None:
        raise cat.CatError(f"invalid civ setting {spec!r}")
    name, baud, address = parsed
    try:
        port = open_serial(name, baud)
    except (OSError, ImportError, AttributeError) as exc:
        raise cat.CatError(f"{name}: {exc}") from exc
    try:
        radio = Yaesu(port) if address == YAESU else Civ(port, address)
        freq = radio.frequency()
        old = radio.mode()
        if hf:
            if not is_hf(freq):
                return freq, old, None, ""
            if isinstance(radio, Yaesu):
                return freq, old, "DATA-USB", radio.set_hf_usb_data()
            return freq, old, "USB-D", radio.set_hf_usb_data()
        if not is_vhf(freq):
            return freq, old, None, ""
        return freq, old, radio.set_packet_fm(), ""
    finally:
        port.close()


def _via_rigctld(spec: str, hf: bool) -> Optional[tuple[int, str, Optional[str], str]]:
    parsed = cat.parse_rig(spec)
    if parsed is None:
        raise cat.CatError(f"invalid rig setting {spec!r}")
    client = cat.RigctldClient(*parsed)
    freq, old = client.read_state()
    if hf:
        if not is_hf(freq):
            return freq, old, None, ""
        new, note = _set_hf_rigctld(client)
        return freq, old, new, note
    if not is_vhf(freq):
        return freq, old, None, ""
    for mode, width in (("PKTFM", "15000"), ("PKTFM", "0"),
                        ("FM", "15000"), ("FM", "0")):
        reply = client._request(f"M {mode} {width}", 1)[0].upper()
        if reply == "RPRT 0":
            return freq, old, mode, ""
    raise cat.CatError("the radio refused FM")


def _set_hf_rigctld(client: cat.RigctldClient) -> tuple[str, str]:
    """rigctld: ``M PKTUSB 3000``, sonst ``M PKTUSB 0``, sonst ``M USB 3000``.

    Liefert (Betriebsart, Filter-Notiz).  Hamlib waehlt nur eine der
    Filterstufen des Geraets, die wirkliche Breite ist darueber nicht sicher
    lesbar (IC-7100 meldet 2400 Hz bei 3600 Hz am Geraet)."""
    check = "check that the filter is 3 kHz or wider"
    for command, mode, note in (("M PKTUSB 3000", "PKTUSB", "wide filter requested, " + check),
                                ("M PKTUSB 0", "PKTUSB", check),
                                ("M USB 3000", "USB", "wide filter requested, " + check)):
        reply = client._request(command, 1)[0].upper()
        if reply == "RPRT 0":
            return mode, note
    raise cat.CatError("the radio refused USB")


def prepare(rig: str = "", civ: str = "", hf: bool = False,
            vhf: bool = True) -> Optional[str]:
    """Beim Start oder im Setup ausfuehren.  Liefert eine Meldung oder ``None``.

    ``hf`` schaltet Kurzwelle auf USB-D (nur Setup); ``vhf`` schaltet UKW/UHF
    auf FM-D (Programmstart).  Beim reinen HF-Setup ist ``vhf=False``, damit
    auch auf UKW kein FM-D gesetzt wird."""
    try:
        if (civ or "").strip():
            result = _via_civ(civ, hf=hf)
        elif (rig or "").strip():
            result = _via_rigctld(rig, hf=hf)
        else:
            return None
    except cat.CatError as exc:
        return f"CAT: radio not checked ({exc})"
    freq, old, new, note = result
    mhz = f"{freq / 1e6:.3f} MHz"
    if hf:
        if new is None:
            return f"CAT: {mhz}, mode {old}: not on HF, nothing changed"
        suffix = f", {note}" if note else ""
        if new == old:
            return f"CAT: {mhz}, mode {old} unchanged{suffix}"
        return f"CAT: {mhz}, mode {old} -> {new}{suffix}"
    if new is None:
        return f"CAT: {mhz}, mode {old} unchanged"
    if new == old:
        return f"CAT: {mhz}, mode {old} unchanged, widest filter set"
    return f"CAT: {mhz}, mode {old} -> {new} (widest filter)"


def main(argv: Optional[list[str]] = None) -> int:
    """Kommandozeile: ``python3 -m gnos_ng.rigmode [--hf] --rig HOST:PORT``
    oder ``--civ SPEC``.  ``--hf`` stellt Kurzwelle auf USB-D (mind. 3 kHz);
    ohne ``--hf`` bleibt es beim FM-D auf UKW/UHF.  Exit 0 auch wenn das
    Geraet nicht antwortet; Exit 2 nur bei falschem Aufruf."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="python3 -m gnos_ng.rigmode",
        description="Set the radio to FM-D (VHF/UHF) or USB-D (HF, >= 3 kHz).")
    parser.add_argument("--rig", metavar="HOST:PORT",
                        help="rigctld address (e.g. 127.0.0.1:4532)")
    parser.add_argument("--civ", metavar="SPEC",
                        help="serial CAT (e.g. COM1:19200:A2 or COM5:38400:yaesu)")
    parser.add_argument("--hf", action="store_true",
                        help="set HF (below 30 MHz) to USB-D with a >= 3 kHz filter")
    args = parser.parse_args(argv)
    if not args.rig and not args.civ:
        parser.error("give --rig HOST:PORT or --civ SPEC")
    message = prepare(rig=args.rig or "", civ=args.civ or "",
                      hf=args.hf, vhf=not args.hf)
    if message:
        print(message)
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main())
