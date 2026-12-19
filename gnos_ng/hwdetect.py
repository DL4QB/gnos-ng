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
    python3 -m gnos_ng.hwdetect cm108 [--json yes]
        -> Name  HID  GPIO  Karte  vid:pid  writable  usb-Pfad
"""

from __future__ import annotations

import array
import ctypes
import glob
import json
import math
import os
import re
import subprocess
import sys
from ctypes import wintypes
from dataclasses import dataclass
from typing import Optional

SYS = "/sys"
PROC = "/proc"
DEV = "/dev"

# USB-Hersteller-Kennungen
TI_CODEC = ("08bb", ("2900", "2901", "2902", "2904", "2910"))
CMEDIA = "0d8c"

# C-Media-CM108/CM119-HID-Kennungen fuer die GPIO-PTT (Vendor: Produkte).
# Digirig Lite (CM108/CM119) und aehnliche USB-Soundkarten mit GPIO-PTT.
CM_HID = {
    "0d8c": ("000c", "000e", "013c", "0012", "0139", "013a", "0013",
             "0014", "0150"),
    "0c76": ("0000",),   # JMTek (CM108-Klone)
}

# GUID der Windows-HID-Geraeteklasse (fuer Direwolf- und CreateFile-Pfade).
HID_CLASS_GUID = "4d1e55b2-f16f-11cf-88cb-001111000030"

# Zugriffsrechte fuer CreateFileW auf den HID-Knoten (wie unter Windows belegt).
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_OPEN_EXISTING = 3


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


# -- HID-Geraete fuer die CM108-PTT (GPIO ueber /dev/hidrawN) --------------
@dataclass
class HidDevice:
    device: str               # /dev/hidrawN
    label: str
    card: str                 # ALSA-Kartenkennung am selben USB-Geraet, sonst ""
    usb_path: str             # z. B. "3-7"
    vendor: str
    product: str
    writable: bool


def _is_cm_hid(vendor: str, product: str) -> bool:
    return product.lower() in CM_HID.get(vendor.lower(), ())


def hid_path_from_instance_id(instance_id: str) -> str:
    """Windows-HID-Pfad fuer Direwolf/CreateFile aus einer InstanceId bauen.

    ``\\?\\`` + InstanceId (alles klein, ``\\`` -> ``#``) + ``#{GUID}``.
    """
    node = (instance_id or "").strip().lower().replace("\\", "#")
    if not node:
        return ""
    return f"\\\\?\\{node}#{{{HID_CLASS_GUID}}}"


def _json_field(item: dict, key: str) -> str:
    """Feld case-insensitiv aus einem PowerShell-JSON-Objekt lesen."""
    for k, v in item.items():
        if isinstance(k, str) and k.lower() == key.lower():
            return str(v or "") if v is not None else ""
    return ""


def _parse_hid_json(text: str) -> list[dict]:
    """``ConvertTo-Json``-Ausgabe robust zu einer Liste von Dicts machen.

    Ein einzelnes Objekt, eine Liste, ``null`` oder leer liefern eine Liste;
    kaputtes JSON liefert ``[]``.
    """
    text = (text or "").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return []
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return [d for d in data if isinstance(d, dict)]
    return []


def _vid_pid_from_instance_id(instance_id: str) -> tuple[str, str]:
    """(vendor, product) kleingeschrieben aus einer Windows-InstanceId."""
    vendor = ""
    product = ""
    m = re.search(r"VID_([0-9A-Fa-f]{4})", instance_id or "")
    if m:
        vendor = m.group(1).lower()
    m = re.search(r"PID_([0-9A-Fa-f]{4})", instance_id or "")
    if m:
        product = m.group(1).lower()
    return vendor, product


def _match_windows_card(product_name: str, sound_cards: list) -> str:
    """Direwolf-Kennung (``"<ein> <aus>"``), wenn genau EINE Windows-Soundkarte
    den Produktnamen der USB-Komponente traegt; sonst leer."""
    token = (product_name or "").strip().lower()
    if not token or not sound_cards:
        return ""
    hits = []
    for c in sound_cards:
        name = (c.get("name") or "").strip()
        low = name.lower()
        prod = name.partition("(")[2].rstrip(" )").lower()
        if token in low or (prod and (token in prod or prod in token)):
            hits.append(c)
    return hits[0].get("id", "") if len(hits) == 1 else ""


def _hid_device_from_item(item: dict, sound_cards: list) -> Optional[HidDevice]:
    """Ein PnP-JSON-Objekt zu einem ``HidDevice`` (``None``, wenn kein CM1xx)."""
    instance_id = _json_field(item, "InstanceId")
    if not instance_id:
        return None
    vendor, product = _vid_pid_from_instance_id(instance_id)
    if not _is_cm_hid(vendor, product):
        return None
    parent_id = _json_field(item, "ParentInstanceId")
    parent_name = _json_field(item, "ParentFriendlyName")
    # Name der Audio-Schnittstelle desselben USB-Geraets (z. B. "USB Audio Device")
    audio_name = _json_field(item, "AudioFriendlyName").strip()
    usb_path = (parent_id or instance_id).strip()
    label = audio_name or parent_name.strip() or "C-Media USB Audio Device"
    return HidDevice(
        device=hid_path_from_instance_id(instance_id),
        label=label,
        card=_match_windows_card(audio_name or parent_name, sound_cards),
        usb_path=usb_path,
        vendor=vendor,
        product=product,
        writable=True,
    )


def _windows_hid_query(run=subprocess.run) -> str:
    """CM1xx-HID-Schnittstellen per PowerShell abfragen; bei Fehler leerer Text."""
    if os.name != "nt":
        return ""
    cmd = (
        # Ausgabe als UTF-8 ohne BOM: deutsche Windows-Systeme liefern sonst die
        # OEM-Codepage (Umlaute) und Python bricht beim Dekodieren ab
        "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false\n"
        "$ErrorActionPreference = 'SilentlyContinue'\n"
        "Get-PnpDevice -PresentOnly -Class HIDClass |\n"
        "  Where-Object { $_.InstanceId -like 'HID\\VID_*' } |\n"
        "  ForEach-Object {\n"
        "    $id = $_.InstanceId\n"
        "    $parentId = (Get-PnpDeviceProperty -InstanceId $id "
        "-KeyName 'DEVPKEY_Device_Parent').Data\n"
        "    $parent = Get-PnpDevice -PresentOnly | "
        "Where-Object { $_.InstanceId -eq $parentId } | Select-Object -First 1\n"
        "    [PSCustomObject]@{\n"
        "      InstanceId = $id\n"
        "      FriendlyName = $_.FriendlyName\n"
        "      ParentInstanceId = $parent.InstanceId\n"
        "      ParentFriendlyName = $parent.FriendlyName\n"
        "      AudioFriendlyName = (Get-PnpDevice -PresentOnly -Class MEDIA | "
        "Where-Object { $_.InstanceId -like ($id -replace '^HID\\\\(VID_[0-9A-F]{4}&PID_[0-9A-F]{4}).*', 'USB\\$1*') } | "
        "Select-Object -First 1).FriendlyName\n"
        "    }\n"
        "  } | ConvertTo-Json -Compress"
    )
    try:
        out = run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True, text=True, timeout=10,
            encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if getattr(out, "returncode", 1) != 0:
        return ""
    return out.stdout or ""


def _hid_devices_windows(sound_cards: Optional[list] = None,
                         run=subprocess.run) -> list[HidDevice]:
    """Windows-Zweig: CM1xx-HID-Geraete mit Soundkarten-Zuordnung."""
    if sound_cards is None:
        from . import stationsetup  # lazy: liefert _detect_windows_sound()
        try:
            sound_cards = stationsetup._detect_windows_sound()
        except Exception:
            sound_cards = []
    found: list[HidDevice] = []
    for item in _parse_hid_json(_windows_hid_query(run)):
        try:
            dev = _hid_device_from_item(item, sound_cards)
        except Exception:
            dev = None
        if dev is not None:
            found.append(dev)
    return found


def hid_devices() -> list[HidDevice]:
    """CM108/CM119-HID-Geraete mit Soundkarten-Zuordnung.

    Linux: ``/dev/hidrawN``; Windows: HID-Pfade aus ``\\?\\hid#...``.
    """
    if os.name == "nt":
        return _hid_devices_windows()
    card_by_path: dict[str, str] = {}
    try:
        cards = sound_cards()
    except Exception:
        cards = []
    for c in cards:
        usb = usb_device_dir(f"{SYS}/class/sound/card{c.num}/device")
        if usb:
            card_by_path.setdefault(os.path.basename(usb), c.card_id)
    found: list[HidDevice] = []
    for dev in sorted(glob.glob(f"{DEV}/hidraw*")):
        sysdir = f"{SYS}/class/hidraw/{os.path.basename(dev)}/device"
        usb = usb_device_dir(sysdir)
        if not usb:
            continue
        vendor = _read(os.path.join(usb, "idVendor")).lower()
        product = _read(os.path.join(usb, "idProduct")).lower()
        if not _is_cm_hid(vendor, product):
            continue
        usb_path = os.path.basename(usb)
        label = (_read(os.path.join(usb, "product")).strip()
                 or "C-Media USB Audio Device")
        found.append(HidDevice(
            device=dev, label=label,
            card=card_by_path.get(usb_path, ""),
            usb_path=usb_path, vendor=vendor, product=product,
            writable=os.access(dev, os.W_OK)))
    return found


def cm108_interfaces() -> list[dict]:
    """CM108-USB-Interfaces (z. B. Digirig Lite) fuer die Funkgeraete-Auswahl.

    Liefert zu jedem C-Media-HID-Geraet aus :func:`hid_devices` einen Eintrag
    mit Anzeigename, HID-Pfad, GPIO, Soundkarten-Kennung und USB-Kennung.
    Digirig Lite (VID 0d8c, PID 0012) kommt zuerst; die Kennung teilen sich
    auch andere CM108-Adapter, Digirig Lite ist aber die haeufigste.
    """
    found: list[dict] = []
    for h in hid_devices():
        vendor = (h.vendor or "").lower()
        product = (h.product or "").lower()
        digirig = vendor == "0d8c" and product == "0012"
        if digirig:
            entry = {
                "kind": "cm108",
                "id": "digirig-lite",
                "name": "Digirig Lite",
                "note": ("The USB ID is shared with other CM108 adapters; "
                         "Digirig Lite is the most common."),
            }
        else:
            label = (h.label or "").strip()
            shown = (label if label and label != "C-Media USB Audio Device"
                     else f"{vendor}:{product}")
            entry = {
                "kind": "cm108",
                "id": "cm108-generic",
                "name": f"CM108 USB interface ({shown})",
            }
        entry.update({
            "hid": h.device,
            "gpio": "3",
            "card": h.card,
            "usb_path": h.usb_path,
            "vendor": vendor,
            "product": product,
            "writable": h.writable,
        })
        found.append(entry)
    found.sort(key=lambda e: e["id"] != "digirig-lite")
    return found


def resolve_hidraw(usb_path: str, vendor: str = "", product: str = "") -> str:
    """hidraw-Geraet zu einem USB-Pfad; leer, wenn nicht (mehr) da.

    Linux-spezifisch: unter Windows wird das Geraet nicht umnummeriert.
    """
    if os.name == "nt":
        return ""
    if not usb_path:
        return ""
    for h in hid_devices():
        if h.usb_path != usb_path:
            continue
        if vendor and h.vendor.lower() != vendor.lower():
            continue
        if product and h.product.lower() != product.lower():
            continue
        return h.device
    return ""


def cm108_report(gpio: int, state: int) -> bytes:
    """5-Byte-HID-Report (Report-ID 0) fuer einen CM108-GPIO 1..8."""
    mask = 1 << (gpio - 1)
    return bytes([0, 0, mask if state else 0, mask, 0])


def cm108_ptt_write(hid: str, gpio: int, state: int) -> None:
    """CM108-GPIO per HID-Report setzen (1 = an, 0 = aus). Wirft OSError."""
    if os.name == "nt":
        _cm108_ptt_write_windows(hid, gpio, state)
        return
    fd = os.open(hid, os.O_RDWR | os.O_NONBLOCK)
    try:
        os.write(fd, cm108_report(gpio, state))
    finally:
        os.close(fd)


def _cm108_ptt_write_windows(hid: str, gpio: int, state: int,
                             ctypes_module=None) -> None:
    """Windows-Zweig: CreateFileW/WriteFile/CloseHandle, Handle IMMER schliessen.

    Bei fehlgeschlagenem Oeffnen/Schreiben wird ``OSError`` geworfen
    (``ctypes.WinError``); ein erfolgreich geoeffnetes Handle wird in jedem
    Fall geschlossen.
    """
    ct = ctypes_module or ctypes
    windll = getattr(ct, "WinDLL", None)
    if windll is None:
        raise OSError("ctypes.WinDLL is not available")
    invalid = wintypes.HANDLE(-1).value
    win_error = getattr(ct, "WinError", None)
    get_last_error = getattr(ct, "get_last_error", None)

    def _fail() -> None:
        code = get_last_error() if get_last_error is not None else 0
        if win_error is not None:
            raise win_error(code)
        raise OSError(code, "CM108 PTT HID write failed")

    kernel32 = windll("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.restype = wintypes.HANDLE
    create.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    write = kernel32.WriteFile
    write.restype = wintypes.BOOL
    write.argtypes = [
        wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
    ]
    close = kernel32.CloseHandle
    close.restype = wintypes.BOOL
    close.argtypes = [wintypes.HANDLE]

    handle = create(
        hid,
        _GENERIC_READ | _GENERIC_WRITE,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE,
        None,
        _OPEN_EXISTING,
        0,
        None,
    )
    if handle == invalid:
        _fail()
    try:
        report = cm108_report(gpio, state)
        written = wintypes.DWORD(0)
        if not write(handle, report, len(report), ctypes.byref(written), None):
            _fail()
    finally:
        close(handle)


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
    if what == "cm108":
        try:
            devices = cm108_interfaces()
        except Exception as exc:  # Installer duerfen daran nie scheitern
            print(f"cm108: detection failed: {exc}", file=sys.stderr)
            return 0
        if opts.get("json", "") == "yes":
            print(json.dumps(devices))
            return 0
        for d in devices:
            writable = "yes" if d["writable"] else "no"
            print(f"{d['name']}\t{d['hid']}\t{d['gpio']}\t{d['card']}\t"
                  f"{d['vendor']}:{d['product']}\t{writable}\t{d.get('usb_path', '')}")
        return 0
    print("usage: python3 -m gnos_ng.hwdetect sound|serial|key|cm108",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
