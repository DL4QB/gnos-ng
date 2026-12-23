"""Funkgeraete erkennen (Linux und Windows), nur lesend.

Erkennt angeschlossene Funkgeraete ueber deren CAT-Schnittstelle (Icom CI-V
bzw. Yaesu-CAT), ordnet jedem Geraet die Partner-Ports (PTT) und die
passende Soundkarte zu und prueft PTT per kurzem Tastversuch.  Es wird keine
Hardware veraendert und kein ``rigctld`` gestartet oder beendet.

Ergebnis von :func:`scan` ist ein Dict mit ``radios``, ``serial_ports``,
``sound_cards`` und ``warnings``.  Jeder Treffer traegt ``model`` (Hamlib-ID),
``name``, ``civ_addr``, ``cat_port``, ``cat_baud``, ``freq_hz``,
``ptt_candidates``, ``audio_candidates``, ``audio`` (beste Karte oder leer)
und ``audio_sure``.
"""

from __future__ import annotations

import os
import logging
import re
import time
import uuid
from typing import Optional

from . import cat, hwdetect, rigdetect, rigmode, stationsetup

_log = logging.getLogger(__name__)

# Hersteller-/Namenskennung von USB-Funk-Soundkarten (TI PCM29xx, C-Media).
TI_VENDOR = "08bb"
CMEDIA_VENDOR = "0d8c"


def _is_windows() -> bool:
    return os.name == "nt"


# ---------------------------------------------------------------------------
# Aufzaehlung von Schnittstellen und Soundkarten
# ---------------------------------------------------------------------------
def _enumerate_serial() -> list[dict]:
    out: list[dict] = []
    if _is_windows():
        for p in stationsetup._detect_windows_serial():
            out.append({"device": p.get("device", ""), "tty": p.get("tty", ""),
                        "label": p.get("label", ""), "hub": None})
    else:
        for p in hwdetect.serial_ports():
            out.append({"device": p.device, "tty": p.tty,
                        "label": p.label, "hub": p.hub})
    return out


def _enumerate_sound() -> list[dict]:
    out: list[dict] = []
    if _is_windows():
        for c in stationsetup._detect_windows_sound():
            out.append({"id": c.get("id", ""), "name": c.get("name", ""),
                        "label": c.get("label", ""), "hub": None,
                        "vendor": "", "product": "", "capture": True})
    else:
        for c in hwdetect.sound_cards():
            out.append({"id": c.alsa, "name": c.name,
                        "label": f"{c.card_id}: {c.name}", "hub": c.hub,
                        "vendor": c.vendor, "product": c.product,
                        "capture": c.capture})
    return out


def _real(device: str) -> str:
    try:
        return os.path.realpath(device)
    except (OSError, TypeError):
        return device


def _busy_devices(is_win: bool, foreign: Optional[list[dict]] = None) -> set:
    """Geraete, die ein fremder rigctld (Linux) belegt haelt."""
    busy: set[str] = set()
    if is_win:
        return busy
    for info in foreign if foreign is not None else rigdetect.foreign_rigctlds():
        dev = info.get("device") or ""
        if dev:
            busy.add(_real(dev))
    return busy


def _readlink_target(device: str) -> str:
    """Aktuelles Ziel eines Symlinks (z. B. by-id -> ttyUSB), sonst realpath."""
    if not device:
        return ""
    return _real(device)


def _is_relevant_fd_target(target: str, configured: str = "",
                           resolved: str = "") -> bool:
    """Prueft, ob ein offener FD auf eine serielle Schnittstelle zeigt."""
    if not target:
        return False
    base = target[:-10] if target.endswith(" (deleted)") else target
    if base.startswith("/dev/tty") or base.startswith("/dev/serial/"):
        return True
    if configured and base == configured:
        return True
    if resolved and base == resolved:
        return True
    return False


def _inspect_proc_fds(pid, configured: str = "", resolved: str = "",
                      proc: str = "/proc") -> dict:
    """Liest relevante offene /proc/<pid>/fd-Ziele ohne Fehler nach aussen."""
    pid_str = str(pid) if pid is not None else ""
    if not pid_str.isdigit():
        return {"fds": [], "deleted": [], "error": ""}
    fd_dir = os.path.join(proc, pid_str, "fd")
    try:
        entries = sorted(os.listdir(fd_dir))
    except OSError as exc:
        err = exc.strerror or type(exc).__name__
        return {"fds": [], "deleted": [], "error": err}
    fds: list[str] = []
    deleted: list[str] = []
    seen: set[str] = set()
    for name in entries:
        try:
            target = os.readlink(os.path.join(fd_dir, name))
        except OSError:
            continue
        if not _is_relevant_fd_target(target, configured, resolved):
            continue
        if target in seen:
            continue
        seen.add(target)
        fds.append(target)
        if target.endswith(" (deleted)"):
            deleted.append(target)
    return {"fds": fds, "deleted": deleted, "error": ""}


def _diagnose_stale_fd(configured: str, resolved: str,
                       fd_info: dict) -> tuple[bool, str]:
    """Erkennt veraltete USB-FDs (deleted oder Zielwechsel nach Reconnect)."""
    fds = fd_info.get("fds") or []
    deleted = fd_info.get("deleted") or []
    if deleted:
        detail = f"stale USB fd {', '.join(deleted)}"
        if resolved and resolved != configured:
            detail += f" while {configured} -> {resolved}"
        return True, detail
    if fds and resolved and resolved != configured and resolved not in fds:
        return True, f"stale USB fd {', '.join(fds)} while {configured} -> {resolved}"
    return False, ""


def _shared_hits(foreign: list[dict], serial: list[dict],
                 warnings: list[str], scan_id: str = "") -> list[dict]:
    """Fremde rigctld einzeln pruefen, ohne ihren seriellen Port zu oeffnen."""
    hits = []
    seen = set()
    sid = scan_id or "-"
    timeout_s = 1.5
    for info in foreign:
        model = str(info.get("model") or "")
        if not model.isdigit() or model in ("1", "2"):
            continue
        pid = info.get("pid", "?")
        host = rigdetect._connect_host(str(info.get("host") or ""))
        port = str(info.get("port") or rigdetect.DEFAULT_PORT)
        physical = str(info.get("device") or "")
        resolved = _readlink_target(physical)
        try:
            baud = int(info.get("baud") or 0)
        except ValueError:
            baud = 0
        try:
            endpoint = rigdetect._address(host, str(int(port)))
            parsed = cat.parse_rig(endpoint)
        except (ValueError, OSError) as exc:
            warning = f"rigctld pid {pid} at {host}:{port} has invalid endpoint: {exc}"
            warnings.append(warning)
            _log.warning(
                "radio scan %s: shared rigctld pid=%s model=%s baud=%s "
                "endpoint=%s:%s device=%r target=%r tcp=error(%s)",
                sid, pid, model, baud, host, port, physical, resolved, exc,
            )
            continue
        if parsed is None or endpoint in seen:
            continue
        seen.add(endpoint)
        fd_info = _inspect_proc_fds(pid, physical, resolved)
        stale, stale_detail = _diagnose_stale_fd(physical, resolved, fd_info)
        t0 = time.monotonic()
        try:
            freq = cat.RigctldClient(*parsed, timeout=timeout_s).frequency()
        except (cat.CatError, ValueError, OSError) as exc:
            elapsed = time.monotonic() - t0
            warning = f"rigctld pid {pid} at {host}:{port} does not answer CAT: {exc}"
            if stale:
                warning += f" ({stale_detail}; USB device may have reconnected, restart rigctld)"
            warnings.append(warning)
            _log.warning(
                "radio scan %s: shared rigctld pid=%s model=%s baud=%s "
                "endpoint=%s device=%r target=%r fds=%r fd_error=%r stale=%s "
                "tcp=error(%s) elapsed=%.3fs timeout=%.1fs",
                sid, pid, model, baud, endpoint, physical, resolved,
                fd_info["fds"], fd_info["error"], stale, exc, elapsed, timeout_s,
            )
            continue
        elapsed = time.monotonic() - t0
        matched = next((p for p in serial
                        if physical and _real(p["device"]) == _real(physical)), None)
        name = rigdetect.HAMLIB_NAMES.get(int(model), f"Hamlib model {model}")
        hit = _hit(endpoint, baud, "", model, name, freq)
        hit.update({"shared": True, "physical_cat_port":
                    matched["device"] if matched else physical,
                    "ptt_candidates": []})
        hits.append(hit)
        _log.info(
            "radio scan %s: shared rigctld pid=%s model=%s baud=%s "
            "endpoint=%s device=%r target=%r fds=%r fd_error=%r stale=%s "
            "tcp=ok freq=%s elapsed=%.3fs timeout=%.1fs",
            sid, pid, model, baud, endpoint, physical, resolved,
            fd_info["fds"], fd_info["error"], stale, freq, elapsed, timeout_s,
        )
    return hits


# ---------------------------------------------------------------------------
# Gruppierung: welche Ports gehoeren zu demselben Funkgeraet?
# ---------------------------------------------------------------------------
def _serial_number(device: str) -> str:
    """Seriennummer aus einem by-id-Namen, sonst leer."""
    name = os.path.basename(device or "")
    if not name:
        return ""
    base = re.sub(r"-if\d+-port\d+$|-port\d+$", "", name)
    m = re.search(r"_([AB])$", base)
    if m:
        base = base[:m.start()]
    return base


# ---------------------------------------------------------------------------
# Windows: Zuordnung COM-Port -> Geraeteinstanz aus der Registry
# ---------------------------------------------------------------------------
def _read_windows_serial_map() -> dict[str, str]:
    """COM-Port (GROSS) -> Geraeteinstanz aus der Registry (nur Windows).

    Die Instanz steht unter
    ``HKLM\\SYSTEM\\CurrentControlSet\\Enum\\USB\\<VID_..&PID_..[&MI_xx]>\\
    <instanz>\\Device Parameters\\PortName`` (z. B. ``IC-9700_13004780_A``).
    Der Zugriff ist in diese Funktion gekapselt, damit Tests sie mocken koennen.
    """
    out: dict[str, str] = {}
    if not _is_windows():
        return out
    try:
        import winreg
        root = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Enum\USB",
        )
    except Exception:
        return out
    try:
        dev_idx = 0
        while True:
            try:
                vid_name = winreg.EnumKey(root, dev_idx)
            except OSError:
                break
            dev_idx += 1
            try:
                vid_key = winreg.OpenKey(root, vid_name)
            except OSError:
                continue
            try:
                inst_idx = 0
                while True:
                    try:
                        inst = winreg.EnumKey(vid_key, inst_idx)
                    except OSError:
                        break
                    inst_idx += 1
                    port = _read_port_name(vid_key, inst)
                    if port:
                        out[port.upper()] = inst
            finally:
                winreg.CloseKey(vid_key)
    finally:
        winreg.CloseKey(root)
    return out


def _read_port_name(parent, inst: str) -> str:
    """``PortName`` unter ``<inst>\\Device Parameters``, sonst leer."""
    try:
        import winreg
        key = winreg.OpenKey(parent, f"{inst}\\Device Parameters")
    except OSError:
        return ""
    try:
        value, _kind = winreg.QueryValueEx(key, "PortName")
        return str(value).strip()
    except OSError:
        return ""
    finally:
        winreg.CloseKey(key)


def _instance_key(instance: str) -> str:
    """Instanz ohne A/B-Suffix (Port A und B gehoeren zum selben Geraet)."""
    base = (instance or "").strip()
    m = re.search(r"[_\s]+[AB]$", base)
    if m:
        base = base[:m.start()]
    return base


def _radio_key(port: dict, win_map: Optional[dict] = None) -> Optional[tuple]:
    """Stabiler Schluessel fuer ein Geraet (Hub, by-id-Seriennummer oder
    Windows-Instanz)."""
    hub = port.get("hub")
    if hub:
        return ("hub", hub)
    serial = _serial_number(port.get("device", ""))
    if serial:
        return ("serial", serial)
    if win_map:
        inst = win_map.get((port.get("device", "") or "").strip().upper())
        if inst:
            return ("instance", _instance_key(inst))
    return None


def _partner_ports(cat_port: dict, serial: list[dict],
                   win_map: Optional[dict] = None) -> list[dict]:
    """Die uebrigen Ports desselben Funkgeraets (PTT-Kandidaten)."""
    key = _radio_key(cat_port, win_map)
    if key is None:
        return []
    return [p for p in serial if p is not cat_port
            and _radio_key(p, win_map) == key]


# ---------------------------------------------------------------------------
# Probieren (CAT) und Treffer-Aufbau
# ---------------------------------------------------------------------------
def _hit(device: str, baud: int, addr: str, model, name, freq) -> dict:
    return {
        "model": str(model),
        "name": name,
        "civ_addr": addr,
        "cat_port": device,
        "cat_baud": str(baud),
        "freq_hz": int(freq),
        "ptt_candidates": [],
        "audio_candidates": [],
        "audio": "",
        "audio_sure": False,
    }


_PORT_BUSY = object()


def _probe_port(device: str):
    """Erster Treffer, ``None`` ohne Antwort oder ``_PORT_BUSY`` bei Belegung."""
    for baud in rigdetect.BAUDS:
        errors: list = []
        r = rigdetect.probe(device, baud, error=errors)
        if r:
            return _hit(device, baud, r["ADDR"], r["MODEL"], r["NAME"],
                        r["FREQ"])
        if any(rigdetect.port_busy_error(e) for e in errors):
            return _PORT_BUSY
    for baud in rigdetect.YAESU_BAUDS:
        errors = []
        r = rigdetect.probe_yaesu(device, baud, error=errors)
        if r:
            return _hit(device, baud, r["ADDR"], r["MODEL"], r["NAME"],
                        r["FREQ"])
        if any(rigdetect.port_busy_error(e) for e in errors):
            return _PORT_BUSY
    return None


# ---------------------------------------------------------------------------
# Soundkarte eines Geraets
# ---------------------------------------------------------------------------
def _is_radio_codec(card: dict) -> bool:
    vendor = (card.get("vendor") or "").lower()
    name = (card.get("name") or "").lower()
    if vendor == TI_VENDOR or "usb audio codec" in name:
        return True
    if vendor == CMEDIA_VENDOR or "c-media" in name:
        return True
    return False


def _choose_audio(cat_port: dict, sounds: list[dict], radio_count: int,
                  is_win: bool) -> tuple[list[str], str, bool]:
    """(Kandidaten-IDs, beste Karte, sicher?) fuer ein Funkgeraet."""
    if is_win:
        codecs = [s for s in sounds
                  if "usb audio codec" in (s.get("name") or "").lower()]
        sure = len(codecs) == 1 and radio_count == 1
        audio = codecs[0]["id"] if sure else ""
        return [c["id"] for c in codecs], audio, sure

    cat_hub = cat_port.get("hub")
    same_hub = [s for s in sounds if cat_hub and s.get("hub") == cat_hub]
    codecs = [s for s in sounds if _is_radio_codec(s)]
    candidates = same_hub + [c for c in codecs if c not in same_hub]
    if same_hub:
        return [c["id"] for c in candidates], same_hub[0]["id"], True
    sure = len(codecs) == 1 and radio_count == 1
    audio = codecs[0]["id"] if sure else ""
    return [c["id"] for c in candidates], audio, sure


# ---------------------------------------------------------------------------
# scan()
# ---------------------------------------------------------------------------
def scan(devices: Optional[list[str]] = None) -> dict:
    """Erkennt Funkgeraete, Schnittstellen und Soundkarten (nur lesend)."""
    is_win = _is_windows()
    scan_id = uuid.uuid4().hex[:8]
    started = time.monotonic()
    _log.info("radio scan %s: start platform=%s requested_ports=%r", scan_id,
              "Windows" if is_win else "Linux", devices)
    warnings: list[str] = []
    serial = _enumerate_serial()
    sounds = _enumerate_sound()
    foreign = [] if is_win else rigdetect.foreign_rigctlds()
    busy = _busy_devices(is_win, foreign)
    win_map = _read_windows_serial_map() if is_win else {}
    _log.info("radio scan %s: serial=%r sound=%r busy=%r usb_instances=%r",
              scan_id, serial, sounds, sorted(busy), win_map)

    # Gezielte Scans dienen der Identitaetspruefung bestehender serieller
    # Profile. Dort darf eine TCP-Antwort keinen seriellen Treffer vortaeuschen.
    radios: list[dict] = (
        _shared_hits(foreign, serial, warnings, scan_id=scan_id)
        if devices is None else []
    )
    probed: set[str] = set()
    for port in serial:
        if devices is not None and not any(
                _real(port["device"]).casefold() == _real(d).casefold() for d in devices):
            continue
        rp = _real(port["device"])
        if rp in probed:
            _log.info("radio scan %s: skip partner/already probed port=%r", scan_id, port["device"])
            continue
        probed.add(rp)
        if rp in busy:
            owners = [
                f"pid={info.get('pid', '?')}"
                for info in foreign
                if info.get("device") and _real(info.get("device") or "") == rp
            ]
            warnings.append(f"port {port['device']} is in use")
            _log.info("radio scan %s: skip busy port=%r real=%r owners=%s",
                      scan_id, port["device"], rp, ",".join(owners) or "-")
            continue
        probe_start = time.monotonic()
        hit = _probe_port(port["device"])
        if hit is _PORT_BUSY:
            warnings.append(f"port {port['device']} is in use")
            _log.info("radio scan %s: port=%r busy (open denied) owners=-", scan_id,
                      port["device"])
            continue
        _log.info("radio scan %s: port=%r result=%r elapsed=%.3fs", scan_id,
                  port["device"], hit, time.monotonic() - probe_start)
        if hit is None:
            continue
        siblings = _partner_ports(port, serial, win_map)
        for s in siblings:
            probed.add(_real(s["device"]))
        radios.append(hit)

    # Partner-Ports erst nach dem Proben bilden: Ports, die selbst nicht auf
    # CAT antworten, kommen als PTT in Frage (VM, virtuelle COM-Ports ohne
    # Registry-Instanz).  Ein Geraet mit nur einem Port nutzt den CAT-Port
    # selbst als letzten PTT-Kandidaten.
    cat_devices = {r["cat_port"] for r in radios}
    serial_by_device = {p["device"]: p for p in serial}
    for hit in radios:
        if hit.get("shared"):
            port = next((p for p in serial if _real(p["device"]) ==
                         _real(hit.get("physical_cat_port", ""))), {})
            candidates, audio, sure = _choose_audio(port, sounds, len(radios), is_win)
            hit["audio_candidates"] = candidates
            hit["audio"] = audio
            hit["audio_sure"] = sure
            _log.info(
                "radio scan %s: audio model=%s cat_port=%r physical=%r hub=%r "
                "audio=%r sure=%s candidates=%r",
                scan_id, hit.get("model"), hit.get("cat_port"),
                hit.get("physical_cat_port", ""), port.get("hub"),
                audio, sure, candidates,
            )
            continue
        port = serial_by_device.get(hit["cat_port"], {})
        cands = [s["device"] for s in _partner_ports(port, serial, win_map)]
        if not cands:
            cands = [p["device"] for p in serial
                     if p["device"] != hit["cat_port"]
                     and p["device"] not in cat_devices]
        if not cands:
            cands = [hit["cat_port"]]
        hit["ptt_candidates"] = cands
        cat_port = serial_by_device.get(hit["cat_port"], {})
        candidates, audio, sure = _choose_audio(cat_port, sounds, len(radios), is_win)
        hit["audio_candidates"] = candidates
        hit["audio"] = audio
        hit["audio_sure"] = sure
        _log.info(
            "radio scan %s: audio model=%s cat_port=%r physical=%r hub=%r "
            "audio=%r sure=%s candidates=%r",
            scan_id, hit.get("model"), hit.get("cat_port"),
            "", cat_port.get("hub"), audio, sure, candidates,
        )

    _log.info("radio scan %s: finish elapsed=%.3fs radios=%r warnings=%r", scan_id,
              time.monotonic() - started, radios, warnings)

    try:
        interfaces = hwdetect.cm108_interfaces()
    except Exception:
        interfaces = []

    return {
        "scan_id": scan_id,
        "radios": radios,
        "interfaces": interfaces,
        "serial_ports": [{"device": p["device"], "label": p["label"]}
                         for p in serial],
        "sound_cards": [{"id": s["id"], "name": s["name"], "label": s["label"]}
                        for s in sounds],
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Tests und Hinweise
# ---------------------------------------------------------------------------
def test_cat(hit: dict) -> dict:
    """Frequenz erneut lesen (Bestatigung des CAT-Ports)."""
    device = hit.get("cat_port", "")
    from . import radios
    address = radios.network_cat_address(device)
    if address:
        try:
            freq = cat.RigctldClient(*address, timeout=2).frequency()
            return {"ok": True, "freq_hz": int(freq), "name": "rigctld"}
        except (cat.CatError, ValueError, OSError) as exc:
            _log.info("radio CAT: shared rigctld=%r query failed: %s", device, exc)
            return {"ok": False, "error": str(exc)}
    try:
        baud = int(hit.get("cat_baud") or 0)
    except (TypeError, ValueError):
        return {"ok": False}
    if (hit.get("civ_addr") or "").lower() == "yaesu":
        r = rigdetect.probe_yaesu(device, baud)
    else:
        r = rigdetect.probe(device, baud)
    if r and r.get("FREQ"):
        return {"ok": True, "freq_hz": int(r["FREQ"]),
                "name": r.get("NAME", "")}
    return {"ok": False}


def test_audio(audio: str) -> dict:
    """Soundkarte pruefen (Linux: kurze Aufnahme; Windows: vorhanden ja/nein)."""
    if not audio:
        return {"ok": False, "text": "missing"}
    if _is_windows():
        return {"ok": True, "text": "present"}
    for card in hwdetect.sound_cards():
        if card.alsa == audio:
            return {"ok": True, "text": hwdetect.record_test(card)}
    return {"ok": False, "text": "not found"}


def _set_ptt_line(port, line: str, on: bool) -> bool:
    """RTS/DTR einer offenen seriellen Schnittstelle setzen/loeschen."""
    line = (line or "").upper()
    if line not in ("RTS", "DTR"):
        return False
    if _is_windows():
        return _set_ptt_line_win(port, line, on)
    return _set_ptt_line_posix(port, line, on)


def _set_ptt_line_posix(port, line: str, on: bool) -> bool:
    import fcntl
    import struct
    import termios

    fd = getattr(port, "fd", None)
    if fd is None:
        return False
    bit = termios.TIOCM_RTS if line == "RTS" else termios.TIOCM_DTR
    op = termios.TIOCMBIS if on else termios.TIOCMBIC
    try:
        fcntl.ioctl(fd, op, struct.pack("I", bit))
        return True
    except OSError:
        return False


def _set_ptt_line_win(port, line: str, on: bool) -> bool:
    import ctypes

    handle = getattr(port, "handle", None)
    if handle is None:
        return False
    kernel32 = getattr(port, "_k", None) or ctypes.WinDLL("kernel32",
                                                          use_last_error=True)
    func = kernel32.EscapeCommFunction
    func.restype = ctypes.c_int
    func.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    if line == "RTS":
        code = 3 if on else 4       # SETRTS / CLRRTS
    else:
        code = 5 if on else 6       # SETDTR / CLRDTR
    # handle ist ein wintypes.HANDLE (c_void_p) und wird direkt uebergeben
    return bool(func(handle, code))


def _read_tx_state(port, civ_addr: str) -> Optional[bool]:
    """Sendezustand lesen: Icom CI-V ``1C 00``, Yaesu ``TX;``.

    Yaesu antwortet auf ``TX;`` mit ``0`` (Empfang), ``1`` (per CAT gesendet)
    oder ``2`` (per PTT-Leitung gesendet); ``1`` und ``2`` bedeuten "getastet".
    """
    addr = (civ_addr or "").strip().lower()
    if addr == "yaesu":
        radio = rigmode.Yaesu(port)
        reply = radio.query("TX").strip()
        return reply.endswith("1") or reply.endswith("2")
    try:
        a = int(civ_addr, 16)
    except (ValueError, TypeError):
        return None
    radio = rigmode.Civ(port, a)
    reply = radio.command(b"\x1c\x00")
    if len(reply) >= 3 and reply[0] == 0x1C and reply[1] == 0x00:
        return reply[2] == 0x01
    return None


def test_ptt(cat_port: str, baud: int, civ_addr: str, ptt_port: str,
             line: str) -> dict:
    """Tastet ``line`` auf ``ptt_port`` hoechstens 1 s und liest den Sendezustand.

    Die Leitung wird **immer** im ``finally`` losgelassen (auch bei einer
    Ausnahme), die andere Leitung bleibt aus.  Ergebnis ``{"keyed": True/
    False/None}``.  Ist ``ptt_port`` gleich ``cat_port`` (Geraet mit nur einem
    Port), wird der Port nur einmal geoeffnet und fuer beides benutzt.
    """
    cat = ptt = None
    keyed: Optional[bool] = None
    try:
        cat = rigmode.open_serial(cat_port, baud)
        if ptt_port == cat_port:
            ptt = cat
        else:
            ptt = rigmode.open_serial(ptt_port, baud)
        _set_ptt_line(ptt, line, True)
        time.sleep(0.2)
        keyed = _read_tx_state(cat, civ_addr)
    except Exception:
        keyed = None
    finally:
        try:
            if ptt is not None:
                _set_ptt_line(ptt, line, False)
        except Exception:
            pass
        closed: set[int] = set()
        for port in (cat, ptt):
            try:
                if port is not None and id(port) not in closed:
                    closed.add(id(port))
                    port.close()
            except Exception:
                pass
    return {"keyed": keyed}


def test_ptt_cm108(hid: str, gpio) -> dict:
    """CM108-PTT (HID-Report) kurz tasten; Freigabe IMMER im ``finally``.

    Schickt den 5-Byte-Report (Report-ID 0) ``[0, 0, mask, mask, 0]`` fuer
    GPIO ``gpio`` (1..8), wartet hoechstens 1 s und gibt die PTT danach mit
    ``[0, 0, 0, mask, 0]`` wieder frei.  Der Test sendet nur einen Traeger.
    """
    try:
        g = int(gpio)
    except (TypeError, ValueError):
        return {"ok": False, "error": "invalid CM108 GPIO"}
    if not (1 <= g <= 8):
        return {"ok": False, "error": "invalid CM108 GPIO"}
    # Ungueltiger Pfad: nichts schreiben.
    if not hid or not stationsetup._valid_hid(hid, None):
        return {"ok": False, "error": f"invalid CM108 device {hid}"}
    on = hwdetect.cm108_report(g, 1)
    off = hwdetect.cm108_report(g, 0)
    fd = None
    error = ""
    try:
        try:
            if _is_windows():
                hwdetect.cm108_ptt_write(hid, g, 1)
            else:
                fd = os.open(hid, os.O_RDWR | os.O_NONBLOCK)
                os.write(fd, on)
            time.sleep(1.0)
        except OSError as exc:
            error = f"cannot write {hid}: {exc.strerror or exc}"
        except Exception:
            error = f"cannot test {hid}"
    finally:
        try:
            if _is_windows():
                # Windows: eigener open/close je Aufruf, PTT IMMER freigeben.
                hwdetect.cm108_ptt_write(hid, g, 0)
            elif fd is not None:
                os.write(fd, off)
        except Exception:
            pass
        if fd is not None:
            try:
                os.close(fd)
            except Exception:
                pass
    if error:
        return {"ok": False, "error": error}
    return {"keyed": None, "method": "cm108"}


def find_ptt(hit: dict) -> Optional[dict]:
    """Probiert jeden Kandidaten mit DTR und RTS; erster echter Treffer."""
    try:
        baud = int(hit.get("cat_baud") or 19200)
    except (TypeError, ValueError):
        baud = 19200
    civ = hit.get("civ_addr", "")
    for port in hit.get("ptt_candidates", []):
        for line in ("DTR", "RTS"):
            res = test_ptt(hit["cat_port"], baud, civ, port, line)
            if res.get("keyed") is True:
                return {"ptt_port": port, "ptt_line": line}
    return None


_MODEL_BAUD = {"3081": "19200", "3078": "115200", "3070": "19200",
               "3073": "115200", "3085": "115200", "1035": "4800"}
_ICOM_MODELS = ("3081", "3078", "3070", "3073", "3085")


def model_hints(model_id: str, found_baud: str = "") -> dict:
    """Kurze Menue-Hinweise am Geraet, Schluessel ``"de"``/``"en"``."""
    mid = str(model_id or "")
    baud = _MODEL_BAUD.get(mid)
    de: list[str] = []
    en: list[str] = []
    found = str(found_baud or "")
    if found:
        # gnos hat das Geraet mit dieser Baudrate gefunden: nicht verstellen
        de.append(f"Die CI-V-/CAT-Baudrate passt ({found} Bd) - nicht verstellen.")
        en.append(f"The CI-V/CAT baud rate is fine ({found}) - leave it as it is.")
    elif baud:
        de.append(f"CI-V-/CAT-Baudrate am Geraet auf {baud} Bd stellen.")
        en.append(f"Set the CI-V/CAT baud rate on the radio to {baud}.")
    if mid in _ICOM_MODELS:
        de.append("USB SEND / USB Keying auf DTR stellen (Port B).")
        en.append("Set USB SEND / USB Keying to DTR (port B).")
        de.append("DATA MOD = USB einstellen.")
        en.append("Set DATA MOD = USB.")
    elif mid == "1035":
        de.append("Am Geraet einen Datenmodus (z. B. DATA-USB) waehlen.")
        en.append("Choose a data mode on the radio (e.g. DATA-USB).")
    if not de:
        de.append("Geraet einschalten, CAT anschliessen und Baudrate pruefen.")
        en.append("Switch the radio on, connect CAT and check the baud rate.")
    return {"de": de, "en": en}
