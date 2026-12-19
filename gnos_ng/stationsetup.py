"""Station einrichten: Logik fuer Erkennung, Pruefung, Planung und Schreiben.

Dieses Modul liest den aktuellen Stationszustand aus ``gnos.ini``,
``direwolf.conf`` und ``mercury-gnos.ini``, erkennt serielle Schnittstellen
und Soundkarten fehlertolerant, prueft alle Benutzereingaben streng und
plant bzw. schreibt nur gezielte Aenderungen (mit Sicherung ``.vor-einrichtung``).
Es fuehrt niemals ``sudo`` aus und schreibt keine Systemdateien.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

from . import hwdetect
from .config import Config, is_valid_callsign


def valid_node_host(value: str) -> bool:
    # spaet importiert: web.meshnode laedt den Webserver, der dieses Modul laedt
    from .web.meshnode import valid_node_host as check
    return check(value)

# Verbotene Zeichen in Werten, die in Startbefehlen oder INI/Conf landen
_FORBIDDEN_CHARS = set("\r\n\x00;\"'`$|&<>")

# Reservierte Ports (Mercury, Direwolf KISS, Telnet, MeshCom)
_RESERVED_WEB_PORTS = {8300, 8301, 8100, 8001, 2323, 1799}

# Standard-Ziel fuer HAMNET-Client (wie in setup.sh / setup-common.ps1)
DEFAULT_HAMNET_HOST = "dl4qb.ikev2.hamnet.cloud"
DEFAULT_HAMNET_PORT = 8093

# Schluessel-Muster wie in hamnetkeys.py
_HAMNET_SECRET_RE = re.compile(r"^[!-~]{8,128}$")
_HAMNET_SECRET_BAD = set(",;:")

# Strenge Muster fuer serielle Ports und Soundkarten (wenn nicht in detected)
_LINUX_SERIAL_RE = re.compile(
    r"^/dev/(?:serial/by-id/[A-Za-z0-9._:@+-]+|tty(?:USB|ACM|S)\d+)$"
)
_WIN_SERIAL_RE = re.compile(r"^COM\d{1,3}$", re.IGNORECASE)
_LINUX_ALSA_RE = re.compile(
    r"^(?:(?:plughw|hw):(?:CARD=[A-Za-z0-9_.-]+(?:,DEV=\d+)?|\d+(?:,\d+)?)|default)$"
)
# hidraw-Geraet fuer die CM108-PTT (frei eingetragene Namen im Muster erlaubt)
_HIDRAW_RE = re.compile(r"^/dev/hidraw[0-9]{1,3}$")
# Windows-HID-Pfad fuer die CM108-PTT: "\\?\hid#...{GUID}" (kein "..", keine
# Leerzeichen, nur die in einer InstanceId/GUID vorkommenden Zeichen).
_WIN_HID_RE = re.compile(r"^\\\\\?\\hid#[A-Za-z0-9&_#{}\-]+$")
# Nummer, "<ein> <aus>", Name oder die Windows-Geraetekennung, die das Setup schreibt
_WIN_AUDIO_RE = re.compile(
    r"^(?:\d{1,3}|[A-Za-z0-9 ._()-]{1,120}"
    r"|\{[0-9.]{1,20}\}\.\{[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\})$"
)
_RIG_ADDR_RE = re.compile(r"^[A-Za-z0-9.-]{1,253}:\d{1,5}$")
_CIV_RE = re.compile(
    r"^(?:COM\d{1,3}|/dev/[A-Za-z0-9_./+-]+):\d{4,6}:(?:[0-9A-Fa-f]{2}|yaesu)$",
    re.IGNORECASE,
)

# Funkgeraete-Liste fuer CAT (wie setup.sh und windows/setup-common.ps1)
RADIO_MODELS: list[dict[str, Any]] = [
    {"id": "3070", "name": "Icom IC-7100", "vendor": "icom", "baud": "19200", "civ": "88"},
    {"id": "3073", "name": "Icom IC-7300", "vendor": "icom", "baud": "115200", "civ": "94"},
    {"id": "3085", "name": "Icom IC-705", "vendor": "icom", "baud": "115200", "civ": "A4"},
    {"id": "3081", "name": "Icom IC-9700", "vendor": "icom", "baud": "19200", "civ": "A2"},
    {"id": "3078", "name": "Icom IC-7610", "vendor": "icom", "baud": "115200", "civ": "98"},
    {"id": "1035", "name": "Yaesu FT-991 / FT-991A", "vendor": "yaesu", "baud": "4800", "civ": "yaesu"},
    {"id": "1036", "name": "Yaesu FT-891", "vendor": "yaesu", "baud": "4800", "civ": "yaesu"},
    {"id": "1049", "name": "Yaesu FT-710", "vendor": "yaesu", "baud": "38400", "civ": "yaesu"},
    {"id": "1016", "name": "Yaesu FT-450D", "vendor": "yaesu", "baud": "38400", "civ": "yaesu"},
    {"id": "1015", "name": "Yaesu FT-950", "vendor": "yaesu", "baud": "38400", "civ": "yaesu"},
    {"id": "1023", "name": "Yaesu FT-2000", "vendor": "yaesu", "baud": "38400", "civ": "yaesu"},
    {"id": "1022", "name": "Yaesu FTDX5000", "vendor": "yaesu", "baud": "38400", "civ": "yaesu"},
    {"id": "1032", "name": "Yaesu FTDX1200", "vendor": "yaesu", "baud": "38400", "civ": "yaesu"},
    {"id": "1034", "name": "Yaesu FTDX3000", "vendor": "yaesu", "baud": "38400", "civ": "yaesu"},
    {"id": "1041", "name": "Yaesu FT-818", "vendor": "yaesu", "baud": "38400", "civ": "yaesu"},
    {"id": "1042", "name": "Yaesu FTDX10", "vendor": "yaesu", "baud": "38400", "civ": "yaesu"},
    {"id": "1040", "name": "Yaesu FTDX101D", "vendor": "yaesu", "baud": "38400", "civ": "yaesu"},
    {"id": "1044", "name": "Yaesu FTDX101MP", "vendor": "yaesu", "baud": "38400", "civ": "yaesu"},
    {"id": "2031", "name": "Kenwood TS-590S", "vendor": "kenwood", "baud": "115200", "civ": ""},
    {"id": "2037", "name": "Kenwood TS-590SG", "vendor": "kenwood", "baud": "115200", "civ": ""},
    {"id": "2041", "name": "Kenwood TS-890S", "vendor": "kenwood", "baud": "115200", "civ": ""},
    {"id": "2014", "name": "Kenwood TS-2000", "vendor": "kenwood", "baud": "57600", "civ": ""},
    {"id": "3088", "name": "Xiegu G90", "vendor": "icom", "baud": "19200", "civ": ""},
    {"id": "digirig-lite", "name": "Digirig Lite (USB interface, PTT via CM108, no CAT)",
     "vendor": "digirig", "baud": "", "civ": "", "cat": False, "ptt": "cm108"},
]

VALID_BAUDS = ("4800", "9600", "19200", "38400", "57600", "115200")
VALID_AX25_BAUDS = ("1200", "2400")
RIGCTLD_SERVICE_PATH = Path("/etc/systemd/system/rigctld-gnos.service")


def _clean_text(val: Any) -> str:
    return str(val or "").strip()


def _has_forbidden(val: str) -> bool:
    return any(ch in _FORBIDDEN_CHARS for ch in val)


def _model_by_id(model_id: str) -> Optional[dict[str, Any]]:
    mid = _clean_text(model_id)
    for m in RADIO_MODELS:
        if m["id"] == mid:
            return m
    return None


def _is_vm_linux() -> bool:
    """Prueft, ob Linux in einer VM laeuft (fuer Direwolf TXTAIL)."""
    try:
        out = subprocess.run(
            ["systemd-detect-virt"],
            capture_output=True, text=True, timeout=2,
        )
        val = (out.stdout or "").strip().lower()
        if val and val != "none":
            return True
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        prod = Path("/sys/class/dmi/id/product_name").read_text(
            encoding="utf-8", errors="replace"
        )
        if "VirtualBox" in prod:
            return True
    except OSError:
        pass
    return False


# ---------------------------------------------------------------- Erkennung

def _read_rigctld_service(path: Path = RIGCTLD_SERVICE_PATH) -> Optional[dict[str, str]]:
    """Liest /etc/systemd/system/rigctld-gnos.service nur lesend aus."""
    if os.name == "nt" or not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    exec_line = ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("ExecStart="):
            exec_line = s.split("=", 1)[1].strip()
            break
    if not exec_line:
        return None
    try:
        tokens = shlex.split(exec_line)
    except ValueError:
        return None
    info: dict[str, str] = {"host": "127.0.0.1", "port": "4532", "model": "", "serial": "", "baud": ""}
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if tok in ("-m", "--model") and nxt:
            info["model"] = nxt
            i += 2
        elif tok in ("-r", "--rig-file") and nxt:
            info["serial"] = nxt
            i += 2
        elif tok in ("-s", "--serial-speed") and nxt:
            info["baud"] = nxt
            i += 2
        elif tok in ("-T", "--listen-addr") and nxt:
            info["host"] = nxt
            i += 2
        elif tok in ("-t", "--port") and nxt:
            info["port"] = nxt
            i += 2
        else:
            i += 1
    info["addr"] = f"{info['host']}:{info['port']}"
    return info


def _detect_linux_serial() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    try:
        for p in hwdetect.serial_ports():
            out.append({"device": p.device, "tty": p.tty, "label": p.label})
    except Exception:
        pass
    return out


def _detect_linux_sound() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    try:
        for c in hwdetect.sound_cards():
            out.append({
                "id": c.alsa,
                "name": c.name,
                "label": f"{c.card_id}: {c.name}",
            })
    except Exception:
        pass
    if not out:
        try:
            res = subprocess.run(
                ["arecord", "-l"],
                capture_output=True, text=True, timeout=3,
                env={**os.environ, "LC_ALL": "C"},
            )
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    m = re.match(r"^card\s+(\d+):\s*(\S+)\s*\[([^\]]+)\]", line)
                    if m:
                        cid, name = m.group(2), m.group(3).strip()
                        out.append({
                            "id": f"plughw:CARD={cid},DEV=0",
                            "name": name,
                            "label": f"{cid}: {name}",
                        })
        except (OSError, subprocess.SubprocessError):
            pass
    return out


def _detect_windows_serial() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    try:
        import winreg  # type: ignore[import-not-found]
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DEVICEMAP\SERIALCOMM",
        )
        try:
            idx = 0
            while True:
                try:
                    _name, val, _kind = winreg.EnumValue(key, idx)
                    port = str(val).strip()
                    if port:
                        out.append({"device": port, "tty": port, "label": port})
                    idx += 1
                except OSError:
                    break
        finally:
            winreg.CloseKey(key)
    except Exception:
        pass
    out.sort(key=lambda item: item["device"])
    return out


def pair_windows_sound(inputs: list[str], outputs: list[str]) -> list[dict[str, str]]:
    """Ordnet jedem Eingang den Ausgang derselben Karte zu. Windows zaehlt
    Ein- und Ausgaenge getrennt; die Kennung ist daher "<ein> <aus>"."""
    def card(name: str) -> str:
        return name.partition("(")[2].rstrip(" )").lower()

    result: list[dict[str, str]] = []
    for i, name in enumerate(inputs):
        out_no = next((o for o, other in enumerate(outputs)
                       if card(name) and card(other) == card(name)), i)
        result.append({"id": f"{i} {out_no}", "name": name,
                       "label": f"{i}/{out_no}: {name}"})
    return result


def _detect_linux_hid() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        for h in hwdetect.hid_devices():
            out.append({
                "device": h.device,
                "label": h.label,
                "card": h.card,
                "usb_path": h.usb_path,
                "vendor": h.vendor,
                "product": h.product,
                "writable": h.writable,
            })
    except Exception:
        pass
    return out


def _detect_windows_hid() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        for h in hwdetect.hid_devices():
            out.append({
                "device": h.device,
                "label": h.label,
                "card": h.card,
                "usb_path": h.usb_path,
                "vendor": h.vendor,
                "product": h.product,
                "writable": h.writable,
            })
    except Exception:
        pass
    return out


def _windows_wave_names() -> tuple[list[str], list[str]]:
    """Liest die Windows-waveIn- und waveOut-Geraetenamen getrennt aus."""
    try:
        import ctypes
        from ctypes import wintypes

        head = [
            ("wMid", wintypes.WORD),
            ("wPid", wintypes.WORD),
            ("vDriverVersion", wintypes.UINT),
            ("szPname", wintypes.WCHAR * 32),
            ("dwFormats", wintypes.DWORD),
            ("wChannels", wintypes.WORD),
            ("wReserved1", wintypes.WORD),
        ]

        class WAVEINCAPSW(ctypes.Structure):
            _fields_ = head

        class WAVEOUTCAPSW(ctypes.Structure):
            _fields_ = head + [("dwSupport", wintypes.DWORD)]

        winmm = ctypes.WinDLL("winmm")

        def names(count, query, struct) -> list[str]:
            found = []
            for i in range(int(count())):
                caps = struct()
                ok = query(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0
                found.append((str(caps.szPname).strip() if ok else "") or f"Audio {i}")
            return found

        return (
            names(winmm.waveInGetNumDevs, winmm.waveInGetDevCapsW, WAVEINCAPSW),
            names(winmm.waveOutGetNumDevs, winmm.waveOutGetDevCapsW, WAVEOUTCAPSW),
        )
    except Exception:
        return [], []


def _detect_windows_sound() -> list[dict[str, str]]:
    inputs, outputs = _windows_wave_names()
    return pair_windows_sound(inputs, outputs) if inputs else []


def find_program(name: str) -> str:
    """Pfad eines Modemprogramms: im portablen Windows-Paket liegt es im
    Unterordner (direwolf\\direwolf.exe), sonst wird im PATH gesucht."""
    if os.name == "nt":
        bundled = Path(__file__).resolve().parents[1] / name / f"{name}.exe"
        if bundled.is_file():
            return str(bundled)
    return shutil.which(name) or ""


def detect() -> dict[str, Any]:
    """Erkennt Plattform, serielle Schnittstellen, Soundkarten und Programme."""
    is_win = os.name == "nt"
    serial_ports = _detect_windows_serial() if is_win else _detect_linux_serial()
    sound_cards = _detect_windows_sound() if is_win else _detect_linux_sound()
    hid_devices = _detect_windows_hid() if is_win else _detect_linux_hid()
    try:
        cm108_interfaces = hwdetect.cm108_interfaces()
    except Exception:
        cm108_interfaces = []
    binaries = {
        "direwolf": bool(find_program("direwolf")),
        "mercury": bool(find_program("mercury")),
        "rigctld": bool(shutil.which("rigctld")) if not is_win else False,
    }
    rig_svc = None if is_win else _read_rigctld_service()
    return {
        "platform": "windows" if is_win else "linux",
        "serial_ports": serial_ports,
        "sound_cards": sound_cards,
        "hid_devices": hid_devices,
        "cm108_interfaces": cm108_interfaces,
        "binaries": binaries,
        "rigctld_service": rig_svc,
    }


# ---------------------------------------------------------------- Konfig-Pfade & Parser

def _extract_flag_path(cmd: str, flag: str) -> Optional[Path]:
    if not cmd:
        return None
    try:
        tokens = shlex.split(cmd, posix=(os.name != "nt"))
    except ValueError:
        return None
    for i, tok in enumerate(tokens):
        if tok == flag and i + 1 < len(tokens):
            raw = tokens[i + 1].strip("\"'")
            if raw:
                return Path(raw).expanduser()
    return None


def resolve_direwolf_path(cfg: Config) -> Path:
    """Ermittelt den Pfad zur direwolf.conf (aus Befehlen oder Standard)."""
    for port in cfg.ports():
        for raw_cmd in (port.command, port.direwolf_command):
            p = _extract_flag_path(raw_cmd, "-c")
            if p is not None:
                return p
    return cfg.path.parent / "direwolf.conf"


def resolve_mercury_path(cfg: Config) -> Path:
    """Ermittelt den Pfad zur mercury-gnos.ini (aus Befehlen oder Standard)."""
    mcmd = cfg.get("mercury", "command", "")
    p = _extract_flag_path(mcmd, "-C")
    if p is not None:
        return p
    for port in cfg.ports():
        for raw_cmd in (port.command, port.mercury_command):
            p = _extract_flag_path(raw_cmd, "-C")
            if p is not None:
                return p
    if os.name == "nt":
        for cand in (cfg.path.parent / "mercury.ini", cfg.path.parent / "mercury-gnos.ini"):
            if cand.is_file():
                return cand
        return cfg.path.parent / "mercury.ini"
    return Path.home() / ".config" / "mercury" / "mercury-gnos.ini"


def _parse_direwolf_conf(path: Path) -> dict[str, str]:
    info: dict[str, str] = {"adevice": "", "mycall": "", "modem": "", "ptt": ""}
    if not path.is_file():
        return info
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return info
    for raw in lines:
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split(None, 1)
        if len(parts) < 2:
            continue
        key, val = parts[0].upper(), parts[1].strip()
        if key == "ADEVICE":
            info["adevice"] = val
        elif key == "MYCALL":
            info["mycall"] = val
        elif key == "MODEM":
            info["modem"] = val.split()[0]
        elif key == "PTT":
            info["ptt"] = val
    return info


def _parse_mercury_ini(path: Path) -> dict[str, str]:
    info: dict[str, str] = {
        "input_device": "",
        "output_device": "",
        "ptt_method": "",
        "ptt_device": "",
        "ptt_line": "",
        "hamlib_model": "",
        "hamlib_serial_speed": "",
        "cm108_gpio": "",
    }
    if not path.is_file():
        return info
    try:
        mcfg = Config(path)
    except Exception:
        return info
    info["input_device"] = mcfg.get("main", "input_device", "")
    info["output_device"] = mcfg.get("main", "output_device", "")
    info["ptt_method"] = mcfg.get("ptt", "method", "")
    info["ptt_device"] = mcfg.get("ptt", "device", "")
    info["ptt_line"] = mcfg.get("ptt", "line", "")
    info["hamlib_model"] = mcfg.get("ptt", "hamlib_model", "")
    info["hamlib_serial_speed"] = mcfg.get("ptt", "hamlib_serial_speed", "")
    info["cm108_gpio"] = mcfg.get("ptt", "cm108_gpio", "")
    return info


# ---------------------------------------------------------------- Zustand lesen

def _cm108_from_value(value: str) -> dict[str, str]:
    """``{hid_device, gpio}`` aus dem Rest einer ``PTT CM108 ...``-Zeile.

    Versteht ``3 /dev/hidraw3``, ``-3 /dev/hidraw3`` (invertiert, nur die
    Nummer zaehlt), nur ``/dev/hidraw3`` (GPIO-Vorgabe 3) und unter Windows
    ``3 \\\\?\\hid#...`` (Token beginnt mit ``\\\\?\\hid#``, case-insensitiv).
    """
    gpio = "3"
    hid = ""
    for tok in value.split():
        tok = tok.strip()
        if tok.startswith("/dev/hidraw"):
            hid = tok
        elif tok.lower().startswith(r"\\?\hid#"):
            hid = tok
        elif tok.lstrip("-").isdigit():
            n = int(tok.lstrip("-"))
            if 1 <= n <= 8:
                gpio = str(n)
    return {"hid_device": hid, "gpio": gpio}


def _ptt_from_mercury(mc_info: dict[str, str]) -> dict[str, str]:
    """Liest die PTT-Einstellungen aus den geparsten Mercury-INI-Daten."""
    method = "vox"
    serial = ""
    line = "RTS"
    if mc_info["ptt_method"] == "hamlib":
        method = "cat"
    elif mc_info["ptt_method"] == "serial":
        method = "serial"
        serial = mc_info["ptt_device"]
        if mc_info["ptt_line"].upper() in ("RTS", "DTR"):
            line = mc_info["ptt_line"].upper()
    elif mc_info["ptt_method"] == "cm108":
        method = "cm108"
        return {"method": method, "hid_device": mc_info["ptt_device"],
                "gpio": _cm108_from_value(mc_info["cm108_gpio"])["gpio"]}
    return {"method": method, "serial_port": serial, "serial_line": line}


def _ptt_from_direwolf(dw_ptt: str) -> tuple[dict[str, str], str]:
    """Liest die PTT-Einstellungen aus einer Direwolf-PTT-Zeile."""
    raw = dw_ptt.strip()
    rig_addr = ""
    if raw.upper().startswith("RIG "):
        parts = raw.split(None, 2)
        if len(parts) == 3:
            rig_addr = parts[2].strip()
        return {"method": "cat", "serial_port": "", "serial_line": "RTS"}, rig_addr
    if raw.upper().startswith("CM108"):
        parts = _cm108_from_value(raw)
        return {"method": "cm108", "hid_device": parts["hid_device"],
                "gpio": parts["gpio"]}, ""
    if raw:
        parts = raw.split()
        line = parts[1].upper() if len(parts) > 1 and parts[1].upper() in ("RTS", "DTR") else "RTS"
        return {"method": "serial", "serial_port": parts[0], "serial_line": line}, ""
    return {"method": "vox", "serial_port": "", "serial_line": "RTS"}, ""


def _joined_audio(mc_info: dict[str, str]) -> str:
    """Windows (Geraetenummern): Ein- und Ausgang als "<ein> <aus>"."""
    first = mc_info.get("input_device", "")
    second = mc_info.get("output_device", "")
    if first.isdigit() and second.isdigit():
        return f"{first} {second}"
    return first


def read_state(cfg: Config) -> dict[str, Any]:
    """Liest den aktuellen Stationszustand aus gnos.ini und Modem-Dateien."""
    base = (cfg.get("station", "callsign", "DL1ABC") or "DL1ABC").strip().upper()
    ssid = cfg.getint("station", "ssid", 0)
    # die SSID kann direkt im Rufzeichen stehen (dann gilt wie in local_call sie)
    if "-" in base:
        base, _, suffix = base.partition("-")
        if suffix.isdigit():
            ssid = int(suffix)
    full_call = base if ssid == 0 else f"{base}-{ssid}"

    active_raw = (cfg.get("ports", "active", "") or "").strip()
    active_list = [p.strip().lower() for p in active_raw.split(",") if p.strip()]
    transport = (cfg.get("mercury", "transport", "none") or "none").strip().lower()

    ports = cfg.ports()
    port_map = {p.name: p for p in ports}
    has_hamnet_server = any(p.modem == "hamnet-server" for p in ports)
    hamnet_port_cfg = port_map.get("hamnet") if (
        "hamnet" in port_map and port_map["hamnet"].modem == "hamnet"
    ) else None

    non_hamnet = [name for name in active_list if name != "hamnet"]

    if active_list == ["hamnet"] and transport == "none":
        install_type = "hamnet"
    elif not active_list and transport == "none":
        install_type = "meshcom"
    else:
        install_type = "radio"

    # Funk-Port-Modus erkennen (oder custom bei Handkonfiguration)
    custom_ports: list[str] = []
    if install_type != "radio":
        radio_mode = "hf"
    elif not active_list:
        radio_mode = "hf"
    elif non_hamnet == ["hf"] and "hf" in port_map and port_map["hf"].modem == "mercury":
        radio_mode = "hf"
    elif non_hamnet == ["vhf"] and "vhf" in port_map and port_map["vhf"].modem == "direwolf":
        radio_mode = "vhf"
    elif (
        non_hamnet == ["hf", "vhf"]
        and "hf" in port_map and port_map["hf"].modem == "mercury"
        and "vhf" in port_map and port_map["vhf"].modem == "direwolf"
    ):
        radio_mode = "both"
    elif non_hamnet == ["trx"] and "trx" in port_map and port_map["trx"].modem == "auto":
        radio_mode = "auto"
    else:
        radio_mode = "custom"
        for name in active_list:
            p = port_map.get(name)
            if p is not None:
                custom_ports.append(f"{p.name} ({p.modem})")

    dw_path = resolve_direwolf_path(cfg)
    mc_path = resolve_mercury_path(cfg)
    dw_info = _parse_direwolf_conf(dw_path)
    mc_info = _parse_mercury_ini(mc_path)

    # AX.25-Baudrate
    ax25_baud = "2400"
    if dw_info["modem"] in VALID_AX25_BAUDS:
        ax25_baud = dw_info["modem"]
    else:
        for pname in ("vhf", "trx"):
            if pname in port_map and str(port_map[pname].baud) in VALID_AX25_BAUDS:
                ax25_baud = str(port_map[pname].baud)
                break

    # CAT / rigctld / civ
    rig_addr = ""
    civ = ""
    for pname in ("trx", "vhf"):
        if pname in port_map:
            if port_map[pname].rig and not rig_addr:
                rig_addr = port_map[pname].rig
            if port_map[pname].civ and not civ:
                civ = port_map[pname].civ

    # Die systemweite rigctld-gnos.service (und eine alte mercury-gnos.ini) kann
    # von einer frueheren Einrichtung uebrig sein.  Sie zaehlt nur, wenn die
    # aktuelle Konfiguration rigctld wirklich benutzt (Port-"rig"/civ, Direwolf-
    # PTT "RIG ..." oder aktiver HF-Port mit Hamlib-PTT).  Sonst tauchte nach
    # einer frischen Einrichtung (Digirig, kein CAT) das alte Funkgeraet wieder
    # auf (Pi 19.12.2026: IC-9700).
    uses_rigctld = bool(
        rig_addr or civ
        or dw_info["ptt"].strip().upper().startswith("RIG")
        or ("hf" in active_list or "trx" in active_list))
    rig_svc = _read_rigctld_service() if uses_rigctld else None
    cat_model = ""
    cat_serial = ""
    cat_baud = ""
    if rig_svc:
        cat_model = rig_svc.get("model", "")
        cat_serial = rig_svc.get("serial", "")
        cat_baud = rig_svc.get("baud", "")
    elif mc_info["ptt_method"] == "hamlib" and ("hf" in active_list or "trx" in active_list):
        cat_model = mc_info["hamlib_model"]
        cat_serial = mc_info["ptt_device"]
        cat_baud = mc_info["hamlib_serial_speed"]

    # PTT ermitteln
    dw_ptt_raw = dw_info["ptt"].strip()
    ptt_hf_state = _ptt_from_mercury(mc_info)
    if dw_ptt_raw:
        ptt_state, dw_rig = _ptt_from_direwolf(dw_ptt_raw)
        if dw_rig and not rig_addr:
            rig_addr = dw_rig
    else:
        ptt_state = dict(ptt_hf_state)

    # Digirig Lite erkennen: PTT cm108 ohne CAT-Modell und ein erkanntes HID
    # mit der Digirig-Kennung 0d8c:0012 -> als Modell "digirig-lite" melden.
    if not cat_model and ptt_state.get("method") == "cm108":
        hid_cfg = ptt_state.get("hid_device", "")
        try:
            for it in hwdetect.cm108_interfaces():
                if it.get("id") == "digirig-lite" and (
                        not hid_cfg or it.get("hid") == hid_cfg):
                    cat_model = "digirig-lite"
                    break
        except Exception:
            pass

    # Web-Modus
    web_enabled = cfg.getbool("web", "enabled", False)
    web_host = (cfg.get("web", "host", "127.0.0.1") or "127.0.0.1").strip()
    web_port = cfg.getint("web", "port", 8780)
    if not web_enabled:
        web_mode = "off"
    elif web_host in ("0.0.0.0", "::"):
        web_mode = "lan"
    else:
        web_mode = "local"

    hamnet_enabled = "hamnet" in active_list and hamnet_port_cfg is not None
    return {
        "callsign": base,
        "ssid": ssid,
        "full_call": full_call,
        "install_type": install_type,
        "radio_mode": radio_mode,
        "custom_ports": custom_ports,
        "has_hamnet_server": has_hamnet_server,
        "ax25_baud": ax25_baud,
        "cat": {
            "model": cat_model,
            "serial_port": cat_serial,
            "serial_baud": cat_baud,
            "rig_addr": rig_addr,
            "civ": civ,
        },
        "audio": {
            "hf_device": _joined_audio(mc_info),
            "vhf_device": dw_info["adevice"],
        },
        "ptt": ptt_state,
        "ptt_hf": ptt_hf_state,
        "meshcom": {
            "enabled": cfg.getbool("meshcom", "enabled", False),
            "node_ip": (cfg.get("meshcom", "node_ip", "") or "").strip(),
            "node_call": (cfg.get("meshcom", "node_call", "") or "").strip(),
        },
        "hamnet": {
            "enabled": hamnet_enabled,
            "host": hamnet_port_cfg.host if hamnet_port_cfg else DEFAULT_HAMNET_HOST,
            "port": hamnet_port_cfg.kiss_port if hamnet_port_cfg else DEFAULT_HAMNET_PORT,
            "key_set": bool(hamnet_port_cfg and (hamnet_port_cfg.secret or "").strip()),
        },
        "web": {
            "mode": web_mode,
            "port": web_port,
        },
        "paths": {
            "gnos_ini": str(cfg.path),
            "direwolf_conf": str(dw_path),
            "mercury_ini": str(mc_path),
        },
    }


# ---------------------------------------------------------------- Pruefung

def _valid_serial(val: str, detected: Optional[dict[str, Any]]) -> bool:
    if not val:
        return True
    if _has_forbidden(val):
        return False
    if detected:
        for item in detected.get("serial_ports", []):
            if val in (item.get("device"), item.get("tty")):
                return True
    if os.name == "nt":
        return bool(_WIN_SERIAL_RE.match(val))
    return bool(_LINUX_SERIAL_RE.match(val)) and ".." not in val


def _valid_hid(val: str, detected: Optional[dict[str, Any]]) -> bool:
    if not val:
        return True
    if detected:
        for item in detected.get("hid_devices", []):
            if val == item.get("device"):
                return True
    if os.name == "nt":
        # _WIN_HID_RE ist eine strenge Positivliste (keine Leerzeichen, kein
        # "..", keine Sonderzeichen ausser den in InstanceId/GUID ueblichen).
        return bool(_WIN_HID_RE.match(val))
    if _has_forbidden(val):
        return False
    return bool(_HIDRAW_RE.match(val)) and ".." not in val


def _hid_usb_path(hid_device: str, detected: Optional[dict[str, Any]]) -> str:
    """USB-Pfad (z. B. ``3-7``) zu einem erkannten hidraw-Geraet, sonst leer."""
    if not hid_device or not detected:
        return ""
    for item in detected.get("hid_devices", []):
        if item.get("device") == hid_device:
            return item.get("usb_path", "")
    return ""


def _sound_card_for_hid(card: str, sound_cards: Optional[list[dict]]) -> str:
    """Volle Soundkarten-Kennung zu einer HID-Karte (``HidDevice.card``).

    ``HidDevice.card`` ist unter Linux die ALSA-Kartenkennung (z. B.
    ``"Device"``), unter Windows die Direwolf-Kennung ``"<ein> <aus>"``.  Die
    Soundkarten-Liste liefert die volle Kennung (``plughw:CARD=Device,DEV=0``
    bzw. ``"<ein> <aus>"``); ohne Treffer bleibt die kurze Kennung.
    """
    card = (card or "").strip()
    if not card:
        return ""
    low = card.lower()
    for s in sound_cards or []:
        sid = (s.get("id") or "").strip()
        if not sid:
            continue
        sid_low = sid.lower()
        if sid_low == low or f"card={low}," in sid_low or sid_low.endswith(f"card={low}"):
            return sid
        if (s.get("label") or "").strip().lower().startswith(f"{low}:"):
            return sid
        if (s.get("name") or "").strip().lower() == low:
            return sid
    return card


def _valid_audio(val: str, detected: Optional[dict[str, Any]]) -> bool:
    if not val:
        return True
    if _has_forbidden(val):
        return False
    if detected:
        for item in detected.get("sound_cards", []):
            if val == item.get("id"):
                return True
    if os.name == "nt":
        return bool(_WIN_AUDIO_RE.match(val))
    return bool(_LINUX_ALSA_RE.match(val))


def validate(wanted: dict[str, Any], detected: Optional[dict[str, Any]] = None) -> list[str]:
    """Prueft alle Eingaben streng; liefert eine Liste von Fehlermeldungen."""
    errors: list[str] = []
    if not isinstance(wanted, dict):
        return ["Invalid request payload."]

    # Rufzeichen und SSID
    if "callsign" in wanted or "ssid" in wanted:
        if "callsign" not in wanted or "ssid" not in wanted:
            errors.append("A station callsign and its SSID are both required.")
        base = _clean_text(wanted.get("callsign", "")).upper()
        if not base or "-" in base or _has_forbidden(base) or not is_valid_callsign(base, allow_mesh_ssid=False):
            errors.append("Invalid base callsign.")
        try:
            ssid = int(wanted.get("ssid", 0))
        except (TypeError, ValueError):
            errors.append("Invalid SSID (0-15).")
        else:
            if ssid < 0 or ssid > 15:
                errors.append("SSID must be between 0 and 15.")
            elif ssid == 7:
                errors.append("SSID 7 is reserved for radio mail.")

    # Installationsart und Funk-Ports
    install_type = wanted.get("install_type")
    if install_type is not None and install_type not in ("meshcom", "radio", "hamnet"):
        errors.append("Invalid installation type.")

    radio_mode = wanted.get("radio_mode")
    if radio_mode is not None and radio_mode not in ("hf", "vhf", "both", "auto", "custom"):
        errors.append("Invalid radio port mode.")

    ax25_baud = wanted.get("ax25_baud")
    if ax25_baud is not None and str(ax25_baud) not in VALID_AX25_BAUDS:
        errors.append("AX.25 baud rate must be 1200 or 2400.")

    # CAT
    cat = wanted.get("cat")
    if isinstance(cat, dict):
        model = _clean_text(cat.get("model", ""))
        if model == "digirig-lite":
            # KEIN CAT: keine Modellnummer, Baudrate, CI-V oder serieller Port
            # noetig.  Fehlt aber ein CM108-HID-Geraet (und ist auch keins
            # angegeben), laesst sich die PTT nicht einrichten -> normaler
            # Pflichtfeld-Fehler wie bei jedem anderen fehlenden Pflichtfeld.
            ptt_w = wanted.get("ptt")
            hid = (_clean_text((ptt_w or {}).get("hid_device", ""))
                   if isinstance(ptt_w, dict) else "")
            if not hid and not (detected or {}).get("cm108_interfaces"):
                errors.append("No CM108 USB interface found.")
        elif model and (not model.isdigit() or _has_forbidden(model)):
            errors.append("Invalid CAT radio model.")
        serial_port = _clean_text(cat.get("serial_port", ""))
        if not _valid_serial(serial_port, detected):
            errors.append("Invalid CAT serial port.")
        serial_baud = _clean_text(cat.get("serial_baud", ""))
        if serial_baud and serial_baud not in VALID_BAUDS:
            errors.append("Invalid CAT baud rate.")
        rig_addr = _clean_text(cat.get("rig_addr", ""))
        if rig_addr:
            if _has_forbidden(rig_addr) or not _RIG_ADDR_RE.match(rig_addr):
                errors.append("Invalid rigctld address (expected host:port).")
            else:
                port_part = int(rig_addr.rsplit(":", 1)[1])
                if port_part < 1 or port_part > 65535:
                    errors.append("Invalid rigctld port.")
        civ = _clean_text(cat.get("civ", ""))
        if civ and (_has_forbidden(civ) or not _CIV_RE.match(civ)):
            errors.append("Invalid CI-V/CAT string.")

    # Audio
    audio = wanted.get("audio")
    if isinstance(audio, dict):
        hf_dev = _clean_text(audio.get("hf_device", ""))
        vhf_dev = _clean_text(audio.get("vhf_device", ""))
        if not _valid_audio(hf_dev, detected):
            errors.append("Invalid HF sound card.")
        if not _valid_audio(vhf_dev, detected):
            errors.append("Invalid VHF sound card.")
        if radio_mode == "both" and hf_dev and vhf_dev and hf_dev == vhf_dev:
            errors.append("HF and VHF require two different sound cards.")

    # PTT (UKW/Standard und optional PTT Kurzwelle bei Modus 'both')
    for ptt_key in ("ptt", "ptt_hf"):
        ptt = wanted.get(ptt_key)
        if isinstance(ptt, dict):
            method = _clean_text(ptt.get("method", ""))
            if method and method not in ("cat", "serial", "vox", "cm108"):
                errors.append("Invalid PTT method.")
            if method == "serial":
                p_ser = _clean_text(ptt.get("serial_port", ""))
                p_line = _clean_text(ptt.get("serial_line", "RTS")).upper()
                if not p_ser or not _valid_serial(p_ser, detected):
                    errors.append("Invalid PTT serial port.")
                if p_line not in ("RTS", "DTR"):
                    errors.append("PTT line must be RTS or DTR.")
            elif method == "cm108":
                hid = _clean_text(ptt.get("hid_device", ""))
                if not hid or not _valid_hid(hid, detected):
                    errors.append("Invalid CM108 PTT device.")
                gpio = _clean_text(ptt.get("gpio", "3"))
                if not gpio.isdigit() or not (1 <= int(gpio) <= 8):
                    errors.append("CM108 PTT GPIO must be 1-8.")

    # MeshCom
    mesh = wanted.get("meshcom")
    if isinstance(mesh, dict):
        nip = _clean_text(mesh.get("node_ip", ""))
        ncall = _clean_text(mesh.get("node_call", "")).upper()
        if nip and (_has_forbidden(nip) or not valid_node_host(nip)):
            errors.append("Invalid MeshCom node IP/host.")
        if ncall and (_has_forbidden(ncall) or not is_valid_callsign(ncall, allow_mesh_ssid=True)):
            errors.append("Invalid MeshCom node callsign.")

    # HAMNET
    hn = wanted.get("hamnet")
    if isinstance(hn, dict):
        h_enabled = bool(hn.get("enabled"))
        h_host = _clean_text(hn.get("host", ""))
        if h_enabled and (not h_host or _has_forbidden(h_host) or not valid_node_host(h_host)):
            errors.append("Invalid HAMNET host.")
        if "port" in hn and hn.get("port") not in ("", None):
            try:
                h_port = int(hn.get("port"))
                if h_port < 1 or h_port > 65535:
                    raise ValueError
            except (TypeError, ValueError):
                errors.append("Invalid HAMNET TCP port (1-65535).")
        secret = hn.get("secret")
        if secret is not None:
            sec = _clean_text(secret)
            if sec and (not _HAMNET_SECRET_RE.match(sec) or set(sec) & _HAMNET_SECRET_BAD):
                errors.append("Invalid HAMNET key (8-128 chars, no spaces or , ; :).")

    # Web
    web = wanted.get("web")
    if isinstance(web, dict):
        w_mode = _clean_text(web.get("mode", ""))
        if w_mode and w_mode not in ("off", "local", "lan"):
            errors.append("Invalid web mode.")
        if "port" in web and web.get("port") not in ("", None):
            try:
                w_port = int(web.get("port"))
                if w_port < 1 or w_port > 65535 or w_port in _RESERVED_WEB_PORTS:
                    raise ValueError
            except (TypeError, ValueError):
                errors.append("Invalid or reserved web port.")

    return errors


# ---------------------------------------------------------------- Planung

def _replace_call_in_text(text: str, old_base: str, old_full: str,
                          new_base: str, new_full: str, *, use_full: bool = True) -> Optional[str]:
    """Ersetzt altes Rufzeichen in abgeleiteten Texten, nur wenn vorhanden."""
    if not text:
        return None
    low = text.lower()
    if old_full.lower() in low:
        pattern = re.compile(re.escape(old_full), re.IGNORECASE)
        return pattern.sub(new_full if use_full else new_base, text)
    if old_base.lower() in low:
        pattern = re.compile(re.escape(old_base), re.IGNORECASE)
        return pattern.sub(new_full if use_full else new_base, text)
    return None


def _direwolf_cmd_for(dw_path: Path) -> str:
    if os.name == "nt":
        exe = find_program("direwolf") or "direwolf.exe"
        return f'"{exe}" -c "{dw_path}" -t 0 -X 16'
    return f'direwolf -c "{dw_path}" -t 0 -X 16'


def _mercury_cmd_for(mc_path: Path) -> str:
    if os.name == "nt":
        exe = find_program("mercury") or "mercury.exe"
        return f'"{exe}" -C "{mc_path}"'
    return f'mercury -C "{mc_path}"'


def plan(cfg: Config, wanted: dict[str, Any], detected: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Berechnet einen gezielten Aenderungsplan ohne sofort zu schreiben."""
    det = detected if detected is not None else detect()
    errors = validate(wanted, det)
    if errors:
        return {"ok": False, "errors": errors, "changes": [], "hints": []}

    cur = read_state(cfg)
    hamnet_req = wanted.get("hamnet")
    if isinstance(hamnet_req, dict) and bool(hamnet_req.get("enabled")):
        new_key = _clean_text(hamnet_req.get("secret", ""))
        if not new_key and not cur["hamnet"]["key_set"]:
            return {
                "ok": False,
                "errors": ["HAMNET cannot be activated without a key from DL4QB. Request the key by email first."],
                "changes": [],
                "hints": [],
            }
    ini_edits: list[tuple[str, str, str]] = []
    dw_edits: dict[str, str] = {}
    dw_ptt_comment = ""
    mc_edits: dict[tuple[str, str], str] = {}
    changes: list[dict[str, str]] = []
    hints: list[str] = []
    restart_required = False

    def add_ini(sec: str, key: str, new_val: str, label: str = "") -> None:
        old_val = cfg.get(sec, key, "")
        if str(old_val) == str(new_val) and cfg.cp.has_option(sec, key):
            return
        ini_edits.append((sec, key, str(new_val)))
        changes.append({
            "file": "gnos.ini",
            "section": sec,
            "key": key,
            "old": "***" if key in ("secret", "secrets", "password_hash") and old_val else str(old_val),
            "new": "***" if key in ("secret", "secrets", "password_hash") and new_val else str(new_val),
            "label": label or f"[{sec}] {key}",
        })

    def add_default(sec: str, key: str, val: str) -> None:
        """Nur setzen, wenn der Schluessel fehlt oder leer ist (eigene Werte bleiben)."""
        if cfg.cp.has_section(sec) and str(cfg.cp.get(sec, key, fallback="")).strip():
            return
        add_ini(sec, key, val)

    # 1. Rufzeichen / SSID
    new_base = _clean_text(wanted.get("callsign", cur["callsign"])).upper()
    new_ssid = int(wanted.get("ssid", cur["ssid"]))
    new_full = new_base if new_ssid == 0 else f"{new_base}-{new_ssid}"
    call_changed = (new_base != cur["callsign"]) or (new_ssid != cur["ssid"])

    if call_changed:
        restart_required = True
        # stand die SSID im Rufzeichen, muessen beide Schluessel neu
        embedded = "-" in cfg.get("station", "callsign", "")
        if new_base != cur["callsign"] or embedded:
            add_ini("station", "callsign", new_base, "Callsign")
        if new_ssid != cur["ssid"] or embedded:
            add_ini("station", "ssid", str(new_ssid), "SSID")

        old_base = cur["callsign"]
        old_full = cur["full_call"]

        # Abgeleitete Felder nur mitziehen, wenn sie noch das alte Rufzeichen enthalten
        sysop = cfg.get("station", "sysopname", "")
        rep = _replace_call_in_text(sysop, old_base, old_full, new_base, new_full, use_full=False)
        if rep is not None and rep != sysop:
            add_ini("station", "sysopname", rep)

        host = cfg.get("station", "hostname", "")
        if host.lower() == old_base.lower():
            add_ini("station", "hostname", new_base.lower())

        for sec, key, use_full in (
            ("station", "motd", True),
            ("beacon", "text", True),
            ("ax25", "beacon_text", True),
            ("telnet", "motd", True),
        ):
            val = cfg.get(sec, key, "")
            rep = _replace_call_in_text(val, old_base, old_full, new_base, new_full, use_full=use_full)
            if rep is not None and rep != val:
                add_ini(sec, key, rep)

        dw_path = Path(cur["paths"]["direwolf_conf"])
        if dw_path.is_file():
            dw_cur = _parse_direwolf_conf(dw_path)
            mycall = dw_cur.get("mycall", "").strip().upper()
            if mycall in (old_full.upper(), old_base.upper(), "N0CALL", ""):
                dw_edits["MYCALL"] = new_full
                changes.append({
                    "file": "direwolf.conf",
                    "section": "MYCALL",
                    "key": "MYCALL",
                    "old": mycall,
                    "new": new_full,
                    "label": "Direwolf MYCALL",
                })

    # 2. Installationsart & Funk-Ports
    new_install = wanted.get("install_type", cur["install_type"])
    new_rmode = wanted.get("radio_mode", cur["radio_mode"])
    install_changed = new_install != cur["install_type"]
    rmode_changed = (new_install == "radio" and new_rmode != cur["radio_mode"])

    # HAMNET-Status bestimmen
    hn_req = wanted.get("hamnet") if isinstance(wanted.get("hamnet"), dict) else {}
    new_hn_enabled = bool(hn_req.get("enabled", cur["hamnet"]["enabled"]))
    if new_install == "hamnet":
        new_hn_enabled = True
    hn_changed = (new_hn_enabled != cur["hamnet"]["enabled"])

    dw_path = Path(cur["paths"]["direwolf_conf"])
    mc_path = Path(cur["paths"]["mercury_ini"])
    active_now = [p.strip().lower() for p in cfg.get("ports", "active", "").split(",") if p.strip()]
    server_ports = [p.name for p in cfg.ports()
                    if p.modem == "hamnet-server" and p.name in active_now]

    def set_active(names: list[str]) -> None:
        names = names + [n for n in server_ports if n not in names]
        add_ini("ports", "active", ", ".join(names))

    if install_changed or rmode_changed or (hn_changed and not cur["has_hamnet_server"]):
        restart_required = True
        if new_install == "meshcom":
            add_ini("mercury", "transport", "none")
            add_ini("beacon", "enabled", "no")
            active_ports: list[str] = ["hamnet"] if new_hn_enabled else []
            set_active(active_ports)
            if new_hn_enabled:
                add_ini("ports", "default", "hamnet")
        elif new_install == "hamnet":
            add_ini("mercury", "transport", "none")
            add_ini("beacon", "enabled", "no")
            set_active(["hamnet"])
            add_ini("ports", "default", "hamnet")
        elif new_install == "radio":
            # Nur umschreiben, wenn nicht 'custom' unveraendert blieb
            if new_rmode != "custom":
                transport = "none" if new_rmode == "vhf" else "vara-arq"
                add_ini("mercury", "transport", transport)
                if install_changed:
                    add_ini("beacon", "enabled", "yes")
                ax25_b = str(wanted.get("ax25_baud", cur["ax25_baud"]))
                dw_cmd = _direwolf_cmd_for(dw_path)
                mc_cmd = _mercury_cmd_for(mc_path)

                if new_rmode == "hf":
                    active_ports = ["hf"]
                    default_port = "hf"
                elif new_rmode == "vhf":
                    active_ports = ["vhf"]
                    default_port = "vhf"
                    add_ini("port:vhf", "modem", "direwolf")
                    add_default("port:vhf", "host", "127.0.0.1")
                    add_default("port:vhf", "kiss_port", "8001")
                    add_default("port:vhf", "autostart", "yes")
                    add_default("port:vhf", "command", dw_cmd)
                    add_default("port:vhf", "baud", ax25_b)
                    add_default("port:vhf", "t1_ms", "8000")
                    add_default("port:vhf", "retry", "5")
                    add_default("port:vhf", "tx_overhead_ms", "1000")
                elif new_rmode == "both":
                    active_ports = ["hf", "vhf"]
                    default_port = "hf"
                    add_ini("port:hf", "modem", "mercury")
                    # vorhandene Mercury-Anschluesse aus [mercury] uebernehmen
                    for key, fallback in (("host", "127.0.0.1"), ("port", "8300"),
                                          ("broadcast_port", "8100")):
                        add_default("port:hf", key,
                                    str(cfg.get("mercury", key, "") or fallback))
                    add_ini("port:vhf", "modem", "direwolf")
                    add_default("port:vhf", "host", "127.0.0.1")
                    add_default("port:vhf", "kiss_port", "8001")
                    add_default("port:vhf", "autostart", "yes")
                    add_default("port:vhf", "command", dw_cmd)
                    add_default("port:vhf", "baud", ax25_b)
                    add_default("port:vhf", "t1_ms", "8000")
                    add_default("port:vhf", "retry", "5")
                    add_default("port:vhf", "tx_overhead_ms", "1000")
                elif new_rmode == "auto":
                    active_ports = ["trx"]
                    default_port = "trx"
                    add_ini("port:trx", "modem", "auto")
                    add_default("port:trx", "host", "127.0.0.1")
                    add_default("port:trx", "port", "8300")
                    add_default("port:trx", "broadcast_port", "8100")
                    add_default("port:trx", "kiss_port", "8001")
                    add_default("port:trx", "autostart", "yes")
                    add_default("port:trx", "mercury_command", mc_cmd)
                    add_default("port:trx", "direwolf_command", dw_cmd)
                    add_default("port:trx", "baud", ax25_b)
                    add_default("port:trx", "t1_ms", "8000")
                    add_default("port:trx", "retry", "5")
                    add_default("port:trx", "tx_overhead_ms", "1000")
                else:
                    active_ports = []
                    default_port = "hf"

                if new_hn_enabled and "hamnet" not in active_ports:
                    active_ports.append("hamnet")
                set_active(active_ports)
                add_ini("ports", "default", default_port)
            elif hn_changed:
                # Custom-Ports beibehalten, nur hamnet in active ergaenzen/entfernen
                cur_act = [p.strip().lower() for p in cfg.get("ports", "active", "").split(",") if p.strip()]
                if new_hn_enabled and "hamnet" not in cur_act:
                    cur_act.append("hamnet")
                elif not new_hn_enabled and "hamnet" in cur_act:
                    cur_act.remove("hamnet")
                add_ini("ports", "active", ", ".join(cur_act))

    # Fehlende Programme melden
    if new_install == "radio":
        bins = det.get("binaries", {})
        if new_rmode in ("vhf", "both", "auto") and not bins.get("direwolf", True):
            hints.append("Direwolf was not found in PATH. Install it (e.g. sudo apt install direwolf).")
        if new_rmode in ("hf", "both", "auto") and not bins.get("mercury", True):
            hints.append("Mercury was not found in PATH. Install it via setup.sh or the HERMES repository.")

    # 3. AX.25 Baudrate
    new_ax25_baud = str(wanted.get("ax25_baud", cur["ax25_baud"]))
    if new_ax25_baud != cur["ax25_baud"] and new_install == "radio" and new_rmode in ("vhf", "both", "auto"):
        restart_required = True
        dw_edits["MODEM"] = new_ax25_baud
        changes.append({
            "file": "direwolf.conf",
            "section": "MODEM",
            "key": "MODEM",
            "old": cur["ax25_baud"],
            "new": new_ax25_baud,
            "label": "Direwolf MODEM",
        })
        for pname in ("vhf", "trx"):
            if cfg.cp.has_section(f"port:{pname}"):
                add_ini(f"port:{pname}", "baud", new_ax25_baud)

    # 4. CAT / Audio / PTT (nur wenn im Request enthalten und mit Funk)
    cat_req = wanted.get("cat") if isinstance(wanted.get("cat"), dict) else None
    audio_req = wanted.get("audio") if isinstance(wanted.get("audio"), dict) else None
    ptt_req = wanted.get("ptt") if isinstance(wanted.get("ptt"), dict) else None
    ptt_hf_req = wanted.get("ptt_hf") if isinstance(wanted.get("ptt_hf"), dict) else None

    if new_install == "radio":
        # Digirig Lite: KEIN CAT; CM108-PTT und die zum HID passende
        # Soundkarte werden automatisch ergaenzt, wenn sie fehlen.
        cm108_list = det.get("cm108_interfaces") or []
        first_cm108 = cm108_list[0] if cm108_list else None
        digirig = (cat_req is not None
                   and _clean_text(cat_req.get("model", "")) == "digirig-lite")

        if digirig:
            def _digirig_hid() -> str:
                hid = _clean_text((ptt_req or {}).get("hid_device", ""))
                return hid or (first_cm108["hid"] if first_cm108 else "")

            def _digirig_card(hid: str) -> str:
                for it in cm108_list:
                    if it["hid"] == hid:
                        return it["card"]
                return first_cm108["card"] if first_cm108 else ""

            hid_use = _digirig_hid()
            card_use = _sound_card_for_hid(_digirig_card(hid_use),
                                           det.get("sound_cards"))
            if ptt_req is None:
                ptt_req = {}
            if not _clean_text(ptt_req.get("method", "")):
                ptt_req = {**ptt_req, "method": "cm108"}
            if _clean_text(ptt_req.get("method", "")) == "cm108":
                if not _clean_text(ptt_req.get("hid_device", "")) and hid_use:
                    ptt_req = {**ptt_req, "hid_device": hid_use}
                if not _clean_text(ptt_req.get("gpio", "")):
                    ptt_req = {**ptt_req, "gpio": "3"}
            if audio_req is None:
                audio_req = {}
            if card_use:
                if (new_rmode in ("vhf", "both", "auto")
                        and not _clean_text(audio_req.get("vhf_device", ""))):
                    audio_req = {**audio_req, "vhf_device": card_use}
                if (new_rmode in ("hf", "both", "auto")
                        and not _clean_text(audio_req.get("hf_device", ""))):
                    audio_req = {**audio_req, "hf_device": card_use}

        # CAT
        if cat_req is not None:
            new_model = _clean_text(cat_req.get("model", cur["cat"]["model"]))
            new_ser = _clean_text(cat_req.get("serial_port", cur["cat"]["serial_port"]))
            new_sbaud = _clean_text(cat_req.get("serial_baud", cur["cat"]["serial_baud"]))
            new_rig = _clean_text(cat_req.get("rig_addr", cur["cat"]["rig_addr"]))
            new_civ = _clean_text(cat_req.get("civ", cur["cat"]["civ"]))

            cat_changed = (
                new_model != cur["cat"]["model"]
                or new_ser != cur["cat"]["serial_port"]
                or new_sbaud != cur["cat"]["serial_baud"]
                or new_rig != cur["cat"]["rig_addr"]
                or new_civ != cur["cat"]["civ"]
            )
            if cat_changed and not digirig:
                restart_required = True
                if os.name == "nt":
                    # Windows: civ-String fuer VHF/auto oder direkt uebergeben
                    if new_civ:
                        target_port = "trx" if new_rmode == "auto" else "vhf"
                        if cfg.cp.has_section(f"port:{target_port}") or target_port in ("vhf", "trx"):
                            add_ini(f"port:{target_port}", "civ", new_civ)
                    if new_rig and new_rmode in ("vhf", "both", "auto"):
                        target_port = "trx" if new_rmode == "auto" else "vhf"
                        add_ini(f"port:{target_port}", "rig", new_rig)
                else:
                    # Linux: rigctld-gnos.service pruefen (nur lesend!)
                    rig_svc = det.get("rigctld_service")
                    effective_rig = new_rig or "127.0.0.1:4532"
                    if new_model and new_ser:
                        baud_use = new_sbaud or ((_model_by_id(new_model) or {}).get("baud", "19200"))
                        if (
                            rig_svc
                            and rig_svc.get("model") == new_model
                            and rig_svc.get("serial") == new_ser
                            and (not baud_use or rig_svc.get("baud") == baud_use)
                        ):
                            effective_rig = rig_svc.get("addr", effective_rig)
                        else:
                            hints.append(
                                "rigctld-gnos.service needs admin rights to update. Run:\n"
                                f"sudo tee /etc/systemd/system/rigctld-gnos.service >/dev/null <<'EOF'\n"
                                f"[Unit]\nDescription=Hamlib rigctld for gnos-ng\nAfter=network.target\n\n"
                                f"[Service]\nExecStart=/usr/bin/rigctld -m {new_model} -r {new_ser} -s {baud_use} -T 127.0.0.1 -t 4532\n"
                                f"Restart=always\nRestartSec=3\n\n[Install]\nWantedBy=multi-user.target\nEOF\n"
                                "sudo systemctl daemon-reload && sudo systemctl enable --now rigctld-gnos.service"
                            )
                    # Ohne CAT (z. B. CM108-PTT) kein rig-Eintrag erzwingen
                    if new_rmode in ("vhf", "both", "auto") and (new_model or new_ser or new_rig):
                        target_port = "trx" if new_rmode == "auto" else "vhf"
                        add_ini(f"port:{target_port}", "rig", effective_rig)

        # Audio
        if audio_req is not None:
            new_hf_aud = _clean_text(audio_req.get("hf_device", cur["audio"]["hf_device"]))
            new_vhf_aud = _clean_text(audio_req.get("vhf_device", cur["audio"]["vhf_device"]))
            if new_rmode in ("vhf", "both", "auto") and new_vhf_aud and new_vhf_aud != cur["audio"]["vhf_device"]:
                restart_required = True
                dw_edits["ADEVICE"] = new_vhf_aud
                changes.append({
                    "file": "direwolf.conf",
                    "section": "ADEVICE",
                    "key": "ADEVICE",
                    "old": cur["audio"]["vhf_device"],
                    "new": new_vhf_aud,
                    "label": "Direwolf ADEVICE",
                })
            if new_rmode in ("hf", "both", "auto") and new_hf_aud and new_hf_aud != cur["audio"]["hf_device"]:
                restart_required = True
                parts = new_hf_aud.split()
                pair = len(parts) == 2 and all(x.isdigit() for x in parts)
                mc_edits[("main", "input_device")] = parts[0] if pair else new_hf_aud
                mc_edits[("main", "output_device")] = parts[1] if pair else new_hf_aud
                changes.append({
                    "file": "mercury-gnos.ini",
                    "section": "main",
                    "key": "input_device",
                    "old": cur["audio"]["hf_device"],
                    "new": new_hf_aud,
                    "label": "Mercury audio device",
                })

        # PTT
        def _ptt_req_fields(req: Optional[dict], base: dict) -> dict:
            """Methode/Port/Leitung/hid/gpio aus einem PTT-Request (mit Vorgaben)."""
            return {
                "method": _clean_text((req or {}).get("method", base.get("method", ""))),
                "serial_port": _clean_text((req or {}).get("serial_port", base.get("serial_port", ""))),
                "serial_line": _clean_text((req or {}).get("serial_line", base.get("serial_line", "RTS"))).upper() or "RTS",
                "hid_device": _clean_text((req or {}).get("hid_device", base.get("hid_device", ""))),
                "gpio": _clean_text((req or {}).get("gpio", base.get("gpio", "3"))) or "3",
            }

        def _ptt_changed(new: dict, old: dict) -> bool:
            return (
                new["method"] != old.get("method", "")
                or new["serial_port"] != old.get("serial_port", "")
                or new["serial_line"] != old.get("serial_line", "RTS")
                or new["hid_device"] != old.get("hid_device", "")
                or new["gpio"] != old.get("gpio", "3")
            )

        def _set_direwolf_ptt(new: dict, old_method: str) -> None:
            nonlocal dw_ptt_comment
            dw_ptt_comment = ""
            if new["method"] == "cat":
                rig_use = _clean_text((cat_req or {}).get("rig_addr", cur["cat"]["rig_addr"])) or "127.0.0.1:4532"
                ptt_val = f"RIG 2 {rig_use}"
            elif new["method"] == "serial":
                ptt_val = f"{new['serial_port']} {new['serial_line']}"
            elif new["method"] == "cm108":
                ptt_val = f"CM108 {new['gpio']} {new['hid_device']}"
                if os.name != "nt":
                    usb_path = _hid_usb_path(new["hid_device"], det)
                    if usb_path:
                        dw_ptt_comment = f"# GNOS-CM108 usb={usb_path}"
            else:
                ptt_val = ""
            dw_edits["PTT"] = ptt_val
            changes.append({
                "file": "direwolf.conf",
                "section": "PTT",
                "key": "PTT",
                "old": old_method,
                "new": ptt_val or "VOX",
                "label": "Direwolf PTT",
            })

        def _set_mercury_ptt(new: dict, old_method: str) -> None:
            mc_edits[("ptt", "cm108_gpio")] = None
            mc_edits[("ptt", "line")] = None
            mc_edits[("ptt", "hamlib_model")] = None
            mc_edits[("ptt", "hamlib_serial_speed")] = None
            if new["method"] == "cat":
                rig_use = _clean_text((cat_req or {}).get("rig_addr", cur["cat"]["rig_addr"])) or "127.0.0.1:4532"
                mc_edits[("ptt", "method")] = "hamlib"
                mc_edits[("ptt", "hamlib_model")] = "2"
                mc_edits[("ptt", "device")] = rig_use
            elif new["method"] == "serial":
                mc_edits[("ptt", "method")] = "serial"
                mc_edits[("ptt", "device")] = new["serial_port"]
                mc_edits[("ptt", "line")] = new["serial_line"]
            elif new["method"] == "cm108":
                mc_edits[("ptt", "method")] = "cm108"
                mc_edits[("ptt", "cm108_gpio")] = new["gpio"]
                if os.name == "nt":
                    # Mercury findet den HID-Knoten unter Windows selbst.
                    mc_edits[("ptt", "device")] = None
                else:
                    mc_edits[("ptt", "device")] = new["hid_device"]
            else:
                mc_edits[("ptt", "method")] = "none"
                mc_edits[("ptt", "device")] = None
            changes.append({
                "file": "mercury-gnos.ini",
                "section": "ptt",
                "key": "method",
                "old": old_method,
                "new": new["method"],
                "label": "Mercury PTT",
            })

        if new_rmode == "both":
            # Bei 'both' gehoert 'ptt' nur zu direwolf.conf und wird gegen deren
            # tatsaechlichen Inhalt verglichen (nicht gegen Mercury-Rueckfall).
            if ptt_req is not None:
                dw_actual, _ = _ptt_from_direwolf(_parse_direwolf_conf(dw_path)["ptt"])
                new = _ptt_req_fields(ptt_req, dw_actual)
                if _ptt_changed(new, dw_actual):
                    restart_required = True
                    _set_direwolf_ptt(new, dw_actual["method"])
            # 'ptt_hf' steuert bei 'both' ausschliesslich mercury-gnos.ini;
            # fehlt es im Request, bleibt die Mercury-PTT unveraendert.
            if ptt_hf_req is not None:
                cur_hf = cur["ptt_hf"]
                new_hf = _ptt_req_fields(ptt_hf_req, cur_hf)
                if _ptt_changed(new_hf, cur_hf):
                    restart_required = True
                    _set_mercury_ptt(new_hf, cur_hf["method"])
        elif ptt_req is not None:
            new = _ptt_req_fields(ptt_req, cur["ptt"])
            if _ptt_changed(new, cur["ptt"]):
                restart_required = True
                if new_rmode in ("vhf", "auto"):
                    _set_direwolf_ptt(new, cur["ptt"]["method"])
                if new_rmode in ("hf", "auto"):
                    _set_mercury_ptt(new, cur["ptt"]["method"])

        # neuer VHF-/Both-/Auto-Port ohne CAT-Eintrag: bekannte Angaben uebernehmen
        if (install_changed or rmode_changed) and new_rmode in ("vhf", "both", "auto"):
            target = "port:trx" if new_rmode == "auto" else "port:vhf"
            planned = {(sec, key) for sec, key, _v in ini_edits}
            for key, field_name in (("rig", "rig_addr"), ("civ", "civ")):
                val = _clean_text((cat_req or {}).get(field_name, cur["cat"][field_name]))
                if val and (target, key) not in planned:
                    add_default(target, key, val)

        # Wenn direwolf.conf fehlt, aber gebraucht wird -> Anlegen vormerken
        if new_rmode in ("vhf", "both", "auto") and not dw_path.is_file():
            dw_edits.setdefault("MYCALL", new_full)
            dw_edits.setdefault("MODEM", new_ax25_baud)
            device = _clean_text((audio_req or {}).get("vhf_device", ""))
            if device:
                dw_edits.setdefault("ADEVICE", device)
            method = _clean_text((ptt_req or {}).get("method", ""))
            if method == "cat":
                rig_use = _clean_text((cat_req or {}).get("rig_addr", "")) or "127.0.0.1:4532"
                dw_edits.setdefault("PTT", f"RIG 2 {rig_use}")
            elif method == "serial" and (ptt_req or {}).get("serial_port"):
                dw_edits.setdefault("PTT", f"{_clean_text(ptt_req['serial_port'])} "
                                    f"{_clean_text(ptt_req.get('serial_line', 'RTS')).upper()}")
            elif method == "cm108" and (ptt_req or {}).get("hid_device"):
                gpio = _clean_text((ptt_req or {}).get("gpio", "3")) or "3"
                hid = _clean_text((ptt_req or {}).get("hid_device", ""))
                dw_edits.setdefault("PTT", f"CM108 {gpio} {hid}")
                if os.name != "nt":
                    usb_path = _hid_usb_path(hid, det)
                    if usb_path:
                        dw_ptt_comment = f"# GNOS-CM108 usb={usb_path}"

    # 5. MeshCom
    mesh_req = wanted.get("meshcom")
    if isinstance(mesh_req, dict):
        m_en = bool(mesh_req.get("enabled", cur["meshcom"]["enabled"]))
        m_ip = _clean_text(mesh_req.get("node_ip", cur["meshcom"]["node_ip"]))
        m_call = _clean_text(mesh_req.get("node_call", cur["meshcom"]["node_call"])).upper()
        if m_en != cur["meshcom"]["enabled"]:
            add_ini("meshcom", "enabled", "yes" if m_en else "no", "MeshCom enabled")
            restart_required = True
        if m_ip != cur["meshcom"]["node_ip"]:
            add_ini("meshcom", "node_ip", m_ip, "MeshCom node IP")
            restart_required = True
        if m_call != cur["meshcom"]["node_call"]:
            add_ini("meshcom", "node_call", m_call, "MeshCom node callsign")
            restart_required = True

    # 6. HAMNET-Client (nicht bei hamnet-server)
    if isinstance(hn_req, dict) and not cur["has_hamnet_server"]:
        h_host = _clean_text(hn_req.get("host", cur["hamnet"]["host"])) or DEFAULT_HAMNET_HOST
        h_port = str(int(hn_req.get("port") or cur["hamnet"]["port"] or DEFAULT_HAMNET_PORT))
        if new_hn_enabled:
            add_ini("port:hamnet", "modem", "hamnet")
            add_ini("port:hamnet", "host", h_host)
            add_ini("port:hamnet", "kiss_port", h_port)
            if "secret" in hn_req:
                sec = _clean_text(hn_req.get("secret", ""))
                if sec:
                    add_ini("port:hamnet", "secret", sec, "HAMNET key")
                    restart_required = True
                elif hn_req.get("clear_secret"):
                    add_ini("port:hamnet", "secret", "", "HAMNET key (clear)")
                    restart_required = True
            if h_host != cur["hamnet"]["host"] or int(h_port) != cur["hamnet"]["port"] or hn_changed:
                restart_required = True

    # 7. Weboberflaeche
    web_req = wanted.get("web")
    if isinstance(web_req, dict):
        w_mode = _clean_text(web_req.get("mode", cur["web"]["mode"]))
        w_port = int(web_req.get("port") or cur["web"]["port"] or 8780)
        if w_mode != cur["web"]["mode"]:
            restart_required = True
            if w_mode == "off":
                add_ini("web", "enabled", "no", "Web interface")
            elif w_mode == "local":
                add_ini("web", "enabled", "yes", "Web interface")
                add_ini("web", "host", "127.0.0.1", "Web host")
            elif w_mode == "lan":
                add_ini("web", "enabled", "yes", "Web interface")
                add_ini("web", "host", "0.0.0.0", "Web host")
                if os.name == "nt":
                    hints.append(
                        f'Windows firewall rule (Admin PowerShell): netsh advfirewall firewall add rule name="gnos-ng Web TCP {w_port}" dir=in action=allow protocol=TCP localport={w_port}'
                    )
                else:
                    hints.append(
                        f"If ufw firewall is active, allow home network access: sudo ufw allow {w_port}/tcp"
                    )
        if w_port != cur["web"]["port"]:
            restart_required = True
            add_ini("web", "port", str(w_port), "Web port")

    return {
        "ok": True,
        "errors": [],
        "changes": changes,
        "hints": hints,
        "restart_required": restart_required and bool(changes),
        "ini_edits": ini_edits,
        "direwolf_edits": dw_edits,
        "direwolf_ptt_comment": dw_ptt_comment,
        "mercury_edits": mc_edits,
        "paths": cur["paths"],
        "state_ctx": {
            "full_call": new_full,
            "ax25_baud": new_ax25_baud,
        },
    }


# ---------------------------------------------------------------- Schreiben

def _backup_file(path: Path) -> Optional[Path]:
    if not path.is_file():
        return None
    bak = Path(f"{path}.vor-einrichtung")
    shutil.copy2(path, bak)
    if os.name != "nt":
        try:
            os.chmod(bak, 0o600)
        except OSError:
            pass
    return bak


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    os.replace(tmp, path)
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _is_cm108_comment(stripped: str) -> bool:
    return bool(re.match(r"^#\s*GNOS-CM108\b", stripped))


def _write_direwolf_targeted(path: Path, edits: dict[str, str], ctx: dict[str, str],
                             ptt_comment: str = "") -> None:
    """Ersetzt gezielt ADEVICE/MYCALL/MODEM/PTT oder legt Datei aus Vorlage an."""
    ptt_in_edits = "PTT" in edits
    if path.is_file():
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        remaining = dict(edits)
        out_lines: list[str] = []
        for line in lines:
            stripped = line.strip()
            # Veraltete GNOS-CM108-Kommentarzeile entfernen, wenn die PTT-Zeile
            # neu geschrieben wird (sonst bleibt sie erhalten).
            if ptt_in_edits and _is_cm108_comment(stripped):
                continue
            matched_key = None
            for key in list(remaining.keys()):
                if re.match(rf"^{re.escape(key)}\b", stripped, re.IGNORECASE):
                    matched_key = key
                    break
            if matched_key is not None:
                val = remaining.pop(matched_key)
                if matched_key == "PTT" and ptt_comment:
                    out_lines.append(ptt_comment)
                if matched_key == "PTT" and not val:
                    out_lines.append("# VOX: no PTT line")
                else:
                    out_lines.append(f"{matched_key} {val}")
            else:
                out_lines.append(line)
        for key, val in remaining.items():
            if key == "PTT" and ptt_comment:
                out_lines.append(ptt_comment)
            if key == "PTT" and not val:
                out_lines.append("# VOX: no PTT line")
            else:
                out_lines.append(f"{key} {val}")
        _atomic_write(path, "\n".join(out_lines) + "\n")
        return

    # Vorlage erzeugen (wie setup.sh / Write-DirewolfConf)
    audio = edits.get("ADEVICE", "0" if os.name == "nt" else "default")
    mycall = edits.get("MYCALL", ctx.get("full_call", "DL1ABC"))
    modem = edits.get("MODEM", ctx.get("ax25_baud", "2400"))
    ptt_val = edits.get("PTT", "")
    if ptt_val:
        head = [ptt_comment] if ptt_comment else []
        head.append(f"PTT {ptt_val}")
        ptt_line = "\n".join(head)
    else:
        ptt_line = "# VOX: no PTT line"
    txtail = "50" if (os.name != "nt" and _is_vm_linux()) else "10"
    template = "\n".join([
        "# created by gnos-ng web setup",
        f"ADEVICE {audio}",
        "ACHANNELS 1",
        f"MYCALL {mycall}",
        "CHANNEL 0",
        f"MODEM {modem}",
        "FX25TX 16",
        ptt_line,
        "KISSPORT 8001",
        "AGWPORT 0",
        "TXDELAY 60",
        f"TXTAIL {txtail}",
        "SLOTTIME 20",
        "PERSIST 35",
        "DWAIT 45",
        "",
    ])
    _atomic_write(path, template)


def _write_mercury_targeted(path: Path, edits: dict[tuple[str, str], str]) -> None:
    # Mercury akzeptiert die Sende-Leitung nur klein (rts/dtr/both);
    # ``None`` entfernt einen Schluessel vollstaendig.
    edits = {k: (str(v).lower() if k == ("ptt", "line") and v is not None else v)
             for k, v in edits.items()}
    if path.is_file():
        mcfg = Config(path)
        for (sec, key), val in edits.items():
            if val is None:
                mcfg.remove_option(sec, key)
            else:
                mcfg.set(sec, key, val)
        mcfg.save()
        if os.name != "nt":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        return

    in_dev = edits.get(("main", "input_device"), "0" if os.name == "nt" else "default")
    out_dev = edits.get(("main", "output_device"), in_dev)
    sound_sys = "wasapi" if os.name == "nt" else "alsa"
    ptt_method = edits.get(("ptt", "method"), "none")
    ptt_lines = [f"method = {ptt_method}"]
    if ptt_method == "hamlib":
        ptt_lines.append(f"hamlib_model = {edits.get(('ptt', 'hamlib_model'), '2')}")
        ptt_lines.append(f"device = {edits.get(('ptt', 'device'), '127.0.0.1:4532')}")
    elif ptt_method == "serial":
        ptt_lines.append(f"device = {edits.get(('ptt', 'device'), 'COM1')}")
        ptt_lines.append(f"line = {str(edits.get(('ptt', 'line'), 'RTS')).lower()}")
    elif ptt_method == "cm108":
        if os.name != "nt":
            ptt_lines.append(f"device = {edits.get(('ptt', 'device'), '')}")
        ptt_lines.append(f"cm108_gpio = {edits.get(('ptt', 'cm108_gpio'), '3')}")

    template = "\n".join([
        "; created by gnos-ng web setup",
        "[main]",
        f"sound_system = {sound_sys}",
        f"input_device = {in_dev}",
        f"output_device = {out_dev}",
        "capture_channel = left",
        "arq_tcp_base_port = 8300",
        "broadcast_tcp_port = 8100",
        "verbose = true",
        "",
        "[ptt]",
        *ptt_lines,
        "",
        "[audio]",
        "tx_gain_db = -6.0",
        "",
        "[arq]",
        "call_max_s = 300",
        "",
    ])
    _atomic_write(path, template)


def apply(cfg: Config, plan_result: dict[str, Any]) -> dict[str, Any]:
    """Wendet einen geprueften Plan atomar an und sichert geaenderte Dateien."""
    if not plan_result.get("ok"):
        raise ValueError("Cannot apply an invalid plan.")

    backups: list[str] = []
    ini_edits = plan_result.get("ini_edits") or []
    dw_edits = plan_result.get("direwolf_edits") or {}
    mc_edits = plan_result.get("mercury_edits") or {}
    paths = plan_result.get("paths") or {}

    if ini_edits:
        bak = _backup_file(cfg.path)
        if bak:
            backups.append(str(bak))
        with cfg.transaction():
            for sec, key, val in ini_edits:
                cfg.set(sec, key, val)
            cfg.save()
        if os.name != "nt":
            try:
                os.chmod(cfg.path, 0o600)
            except OSError:
                pass

    if dw_edits:
        dw_path = Path(paths.get("direwolf_conf") or resolve_direwolf_path(cfg))
        bak = _backup_file(dw_path)
        if bak:
            backups.append(str(bak))
        _write_direwolf_targeted(dw_path, dw_edits, plan_result.get("state_ctx") or {},
                                 ptt_comment=plan_result.get("direwolf_ptt_comment", ""))

    if mc_edits:
        mc_path = Path(paths.get("mercury_ini") or resolve_mercury_path(cfg))
        bak = _backup_file(mc_path)
        if bak:
            backups.append(str(bak))
        _write_mercury_targeted(mc_path, mc_edits)

    return {
        "ok": True,
        "backups": backups,
        "hints": plan_result.get("hints") or [],
        "restart_required": bool(plan_result.get("restart_required")),
    }
