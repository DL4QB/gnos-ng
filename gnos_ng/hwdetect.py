"""Soundkarten und serielle Schnittstellen fuer das Linux-Setup erkennen.

Anfaenger koennen mit ``plughw:CARD=CODEC,DEV=0`` oder ``ttyUSB1`` nichts
anfangen.  Dieses Modul gibt verstaendliche Namen, prueft die Aufnahme und
findet die Soundkarte **des Funkgeraets**: Funkgeraete (IC-7100, IC-7300,
IC-705, IC-9700 ...) und Interfaces wie Digirig haben einen eigenen
USB-Hub, an dem CAT-Schnittstelle(n) und Soundkarte gemeinsam haengen
(Messung 28.11.2026 am Pi 5: IC-9700 Port A/B und CODEC unter Hub 3-2).

Aufrufe (Ausgabe tabulatorgetrennt, beste Wahl zuerst)::

    python3 -m gnos_ng.hwdetect sound [--cat /dev/ttyUSB0] [--radio IC-9700]
        -> ALSA-Geraet  Beschreibung  Testergebnis  Punkte
    python3 -m gnos_ng.hwdetect serial [--card CODEC]
        -> Geraet  Beschreibung  gleicher-Hub-wie-Karte(yes/no)
"""

from __future__ import annotations

import array
import glob
import math
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Optional

SYS = "/sys"
PROC = "/proc"
DEV = "/dev"

# USB-Hersteller-Kennungen
TI_CODEC = ("08bb", ("2900", "2901", "2902", "2904", "2910"))
CMEDIA = "0d8c"


# -- USB-Baum ----------------------------------------------------------------
def usb_device_dir(path: str) -> Optional[str]:
    """Verzeichnis des USB-Geraets (mit ``idVendor``) zu einem sysfs-Pfad."""
    current = os.path.realpath(path)
    for _ in range(8):
        if os.path.isfile(os.path.join(current, "idVendor")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return None


def usb_hub(device_dir: Optional[str]) -> Optional[str]:
    """Uebergeordneter Hub; ``None`` am Wurzel-Hub (dort haengt alles)."""
    if not device_dir:
        return None
    parent = os.path.dirname(device_dir)
    if not os.path.isfile(os.path.join(parent, "idVendor")):
        return None
    if os.path.basename(parent).startswith("usb"):
        return None
    return parent


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return ""


# -- serielle Schnittstellen -------------------------------------------------
@dataclass
class SerialPort:
    device: str               # stabiler Name (/dev/serial/by-id/...), sonst tty
    tty: str
    label: str
    hub: Optional[str]


def serial_label(byid: str, tty: str) -> str:
    """Verstaendlicher Name aus dem by-id-Namen."""
    name = os.path.basename(byid) if byid else ""
    radio = re.search(r"(IC-\d{3,4}|FT-\d{3,4}\w?|TS-\d{3}\w?)", name)
    if radio:
        port = re.search(r"_([AB])-if", name)
        extra = ""
        if port:
            extra = (" port A (CAT control)" if port.group(1) == "A"
                     else " port B (keying)")
        return f"{radio.group(1)} USB{extra}"
    if name:
        text = re.sub(r"^usb-", "", name)
        text = re.sub(r"-if\d+.*$", "", text)
        text = text.replace("_", " ")
        text = re.sub(r"USB to UART Bridge( Controller)?", "USB serial", text)
        text = re.sub(r"\b[0-9a-f]{8,}\b", "", text, flags=re.I)
        return " ".join(text.split()) or os.path.basename(tty)
    return f"serial port {os.path.basename(tty)}"


def serial_ports() -> list[SerialPort]:
    byid = {}
    for link in sorted(glob.glob(f"{DEV}/serial/by-id/*")):
        byid[os.path.realpath(link)] = link
    found = []
    for tty in sorted(glob.glob(f"{DEV}/ttyUSB*") + glob.glob(f"{DEV}/ttyACM*")):
        link = byid.get(os.path.realpath(tty), "")
        sysdir = f"{SYS}/class/tty/{os.path.basename(tty)}/device"
        found.append(SerialPort(link or tty, tty, serial_label(link, tty),
                                usb_hub(usb_device_dir(sysdir))))
    return found


def port_for(device: str, ports: list[SerialPort]) -> Optional[SerialPort]:
    if not device:
        return None
    real = os.path.realpath(device)
    return next((p for p in ports
                 if p.device == device or os.path.realpath(p.tty) == real), None)


# -- Soundkarten ---------------------------------------------------------------
@dataclass
class SoundCard:
    num: int
    card_id: str
    name: str
    hub: Optional[str]
    vendor: str = ""
    product: str = ""
    capture: bool = True

    @property
    def alsa(self) -> str:
        return f"plughw:CARD={self.card_id},DEV=0"


def sound_cards() -> list[SoundCard]:
    cards = []
    lines = _read(f"{PROC}/asound/cards").splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"\s*(\d+)\s+\[(\S+)\s*\]:\s*(.*)", line)
        if not m:
            continue
        num, card_id = int(m.group(1)), m.group(2)
        long = lines[i + 1].strip() if i + 1 < len(lines) else ""
        name = m.group(3).split(" - ", 1)[-1].strip() or long
        usb = usb_device_dir(f"{SYS}/class/sound/card{num}/device")
        card = SoundCard(num, card_id, name, usb_hub(usb))
        if usb:
            card.vendor = _read(os.path.join(usb, "idVendor"))
            card.product = _read(os.path.join(usb, "idProduct"))
        card.capture = bool(glob.glob(f"{PROC}/asound/card{num}/pcm*c"))
        cards.append(card)
    return cards


def describe(card: SoundCard, cat_hub: Optional[str] = None,
             radio: str = "") -> tuple[str, int]:
    """(Beschreibung fuer Anfaenger, Punktzahl: hoeher = wahrscheinlicher)."""
    low = f"{card.card_id} {card.name}".lower()
    if cat_hub and card.hub == cat_hub:
        who = radio or "the radio"
        return f"built-in USB sound of {who} (same cable as CAT)", 100
    if "hdmi" in low or "displayport" in low:
        return "sound of a screen (HDMI) - not for the radio", 0
    if card.vendor == TI_CODEC[0] and card.product in TI_CODEC[1]:
        return "USB Audio CODEC - radio or SignaLink sound", 60
    if card.vendor == CMEDIA or "c-media" in low:
        return "C-Media USB sound - Digirig and similar radio interfaces", 55
    if card.vendor:
        if any(k in low for k in ("webcam", "camera", "headset", "dock")):
            return f"USB {card.name} - probably not the radio", 10
        return f"USB sound card: {card.name}", 40
    if any(k in low for k in ("headphone", "bcm2835")):
        return "headphone jack of the computer - not for the radio", 2
    return f"built-in computer sound: {card.name} - usually not the radio", 5


def record_test(card: SoundCard, run=subprocess.run) -> str:
    """Eine Sekunde aufnehmen: ob die Karte geht und ob etwas ankommt."""
    if not card.capture:
        return "no input"
    try:
        out = run(["arecord", "-q", "-D", card.alsa, "-f", "S16_LE", "-r", "8000",
                   "-c", "1", "-d", "1", "-t", "raw"], capture_output=True, timeout=8,
                  env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return "test failed"
    if out.returncode != 0:
        err = (out.stderr or b"").decode("utf-8", "replace").lower()
        return "in use by another program" if "busy" in err else "recording failed"
    return level_text(out.stdout)


def level_text(raw: bytes) -> str:
    samples = array.array("h")
    samples.frombytes(raw[: len(raw) // 2 * 2])
    if not samples:
        return "recording failed"
    rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    if rms < 3:
        return "records OK, silent right now"
    return "records OK, signal arrives"


def ranked_cards(cat_device: str = "", radio: str = "",
                 test: bool = True) -> list[tuple[SoundCard, str, str, int]]:
    ports = serial_ports()
    cat = port_for(cat_device, ports)
    cat_hub = cat.hub if cat else None
    rows = []
    for card in sound_cards():
        text, score = describe(card, cat_hub, radio)
        result = record_test(card) if test else ""
        if result in ("no input", "recording failed", "test failed"):
            score = max(0, score - 50)
        rows.append((card, text, result, score))
    rows.sort(key=lambda r: (-r[3], r[0].num))
    return rows


def serial_rows(card_id: str = "") -> list[tuple[SerialPort, bool]]:
    """Serielle Schnittstellen; die neben der Soundkarte zuerst."""
    hub = next((c.hub for c in sound_cards() if c.card_id == card_id), None)
    rows = [(p, bool(hub) and p.hub == hub) for p in serial_ports()]
    # neben der Karte zuerst, bei zwei Ports eines Funkgeraets der Tast-Port B
    rows.sort(key=lambda r: (not r[1], "keying" not in r[0].label, r[0].tty))
    return rows


def key_line(device: str, line: str, seconds: float = 1.0) -> bool:
    """PTT-Leitung (RTS/DTR) kurz setzen - Probe ohne CAT."""
    import fcntl
    import struct
    import termios
    import time
    bit = termios.TIOCM_DTR if line.upper() == "DTR" else termios.TIOCM_RTS
    try:
        fd = os.open(device, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        # beim Oeffnen setzen Treiber beide Leitungen: erst loslassen
        both = struct.pack("I", termios.TIOCM_DTR | termios.TIOCM_RTS)
        fcntl.ioctl(fd, termios.TIOCMBIC, both)
        time.sleep(0.2)
        try:
            fcntl.ioctl(fd, termios.TIOCMBIS, struct.pack("I", bit))
            time.sleep(seconds)
        finally:
            fcntl.ioctl(fd, termios.TIOCMBIC, both)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def main(argv: Optional[list] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    what = args.pop(0) if args else ""
    opts = {}
    while len(args) >= 2:
        key = args.pop(0).lstrip("-")
        opts[key] = args.pop(0)
    if what == "sound":
        for card, text, result, score in ranked_cards(opts.get("cat", ""),
                                                      opts.get("radio", "")):
            print(f"{card.alsa}\t{text}\t{result}\t{score}")
        return 0
    if what == "serial":
        card = opts.get("card", "")
        m = re.search(r"CARD=([^,]+)", card)
        for port, near in serial_rows(m.group(1) if m else card):
            print(f"{port.device}\t{port.label}\t{'yes' if near else 'no'}")
        return 0
    if what == "key":
        return 0 if key_line(opts.get("device", ""), opts.get("line", "RTS")) else 1
    print("usage: python3 -m gnos_ng.hwdetect sound|serial|key", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
