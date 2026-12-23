"""Funkgeraete-Profile: genau ein Geraet aktiv, Wechsel ohne Neuinstallation.

Ein Profil ist ein exakter Schnappschuss **nur** der geraeteabhaengigen
Konfiguration.  Er wird in ``radios.json`` neben der ``gnos.ini`` abgelegt
(Rechte 0600, atomar).  Alles andere (Rufzeichen, HAMNET-Port samt
Schluesseln, MeshCom, Web, ...) gehoert **nie** in ein Profil und bleibt beim
Umschalten bytegleich erhalten.

Oberstes Ziel: die bestehende, laufende Konfiguration darf nie kaputt gehen.
Bei Abbruch, Fehler oder fehlender Bestaetigung gilt wieder das vorherige
Geraet (``trial`` in ``radios.json``).

Der Kern ist bewusst datenorientiert und haengt nur an ``Config`` (aus
``gnos_ng.config``) sowie den vorhandenen Helfern in ``stationsetup`` und
``rigdetect``/``rigmode``; es wird keine Hardware angesprochen und kein
``rigctld`` gestartet.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Optional

from . import rigdetect, rigmode
from . import stationsetup
from .config import Config

# Abschnitte der gnos.ini, die vollstaendig zu einem Funkgeraet gehoeren.
RADIO_SECTIONS = ("port:hf", "port:vhf", "port:trx")

# Schluessel in [mercury], die geraeteabhaengig sind und daher ins Profil
# gehoeren.  Alle anderen [mercury]-Schluessel (host, port, ...) bleiben
# beim Umschalten unangetastet.
RADIO_MERCURY_KEYS = ("transport", "autostart", "command",
                      "shutdown_process", "shutdown_match")

# Dauer des Probebetriebs in Sekunden (deadline = erster Start + TRIAL_SECONDS).
TRIAL_SECONDS = 300.0

_VERSION = 1

_log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Pfade und Laden/Speichern von radios.json
# ---------------------------------------------------------------------------
def radios_path(cfg) -> Path:
    """Pfad der ``radios.json`` neben der ``gnos.ini``."""
    return Path(cfg.path).resolve().parent / "radios.json"


def _radios_path_from(ini_path) -> Path:
    return Path(ini_path).resolve().parent / "radios.json"


def _load_data(path: Path) -> Optional[dict]:
    """Liest radios.json; bei Fehlern nur eine Logmeldung, nie eine Ausnahme."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        _log.warning("radios.json unreadable: %s", exc)
        return None
    if (not isinstance(data, dict) or data.get("version") != _VERSION
            or not isinstance(data.get("profiles"), list)):
        _log.warning("radios.json has an unsupported format")
        return None
    return data


def _save_data(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stationsetup._atomic_write(path, json.dumps(data, indent=2,
                                                ensure_ascii=False) + "\n")


def _load(cfg) -> Optional[dict]:
    return _load_data(radios_path(cfg))


def _save(cfg, data: dict) -> None:
    _save_data(radios_path(cfg), data)


def _load_from_path(ini_path) -> Optional[dict]:
    return _load_data(_radios_path_from(ini_path))


def _save_from_path(ini_path, data: dict) -> None:
    _save_data(_radios_path_from(ini_path), data)


# ---------------------------------------------------------------------------
# Roh-Text-Helfer fuer die gnos.ini (bytegleich fuer Nicht-Funk-Anteile)
# ---------------------------------------------------------------------------
def _read_ini_lines(cfg) -> list[str]:
    if cfg.path.is_file():
        return cfg.path.read_text(encoding="utf-8-sig").splitlines()
    return []


def _is_section_header(line: str, name: str) -> bool:
    return line.strip().lower() == f"[{name}]"


def _section_range(lines: list[str], name: str) -> Optional[tuple[int, int]]:
    """(Start, Ende) eines Abschnitts; Start ist die Kopfzeile, Ende exklusiv."""
    start = None
    for i, line in enumerate(lines):
        if _is_section_header(line, name):
            start = i
            break
    if start is None:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].lstrip().startswith("["):
            end = j
            break
    return start, end


def _extract_section_text(lines: list[str], name: str) -> Optional[str]:
    r = _section_range(lines, name)
    if r is None:
        return None
    start, end = r
    block = list(lines[start:end])
    while block and block[-1].strip() == "":
        block.pop()
    return "\n".join(block) + "\n"


def _key_line_re(key: str) -> "re.Pattern":
    return re.compile(r"^\s*" + re.escape(key) + r"\s*=(.*)$", re.IGNORECASE)


def _find_key_line(lines: list[str], section: str, key: str) -> Optional[str]:
    r = _section_range(lines, section)
    if r is None:
        return None
    pat = _key_line_re(key)
    for i in range(r[0] + 1, r[1]):
        if pat.match(lines[i]):
            return lines[i]
    return None


def _remove_section(lines: list[str], name: str) -> list[str]:
    r = _section_range(lines, name)
    if r is None:
        return lines
    return lines[:r[0]] + lines[r[1]:]


def _append_section(lines: list[str], block: str) -> list[str]:
    out = list(lines)
    while out and out[-1].strip() == "":
        out.pop()
    if out:
        out.append("")
    out.extend(block.rstrip("\n").split("\n"))
    return out


def _set_section_key(lines: list[str], section: str, key: str,
                     value_line: Optional[str]) -> list[str]:
    """Ersetzt/entfernt/ergaenzt ``key`` in ``[section]``.

    ``value_line`` ist die komplette Zeile (z. B. ``"transport = none"``)
    oder ``None``, um den Schluessel zu entfernen.  Ein vorhandener Schluessel
    wird an seiner Stelle ersetzt (nicht ans Abschnittsende verschoben).
    """
    sidx = None
    for i, ln in enumerate(lines):
        if _is_section_header(ln, section):
            sidx = i
            break
    if sidx is None:
        if value_line is None:
            return lines
        return lines + [f"[{section}]", value_line]
    eidx = len(lines)
    for j in range(sidx + 1, len(lines)):
        if lines[j].lstrip().startswith("["):
            eidx = j
            break
    pat = _key_line_re(key)
    for i in range(sidx + 1, eidx):
        if pat.match(lines[i]):
            if value_line is None:
                return lines[:i] + lines[i + 1:]
            return lines[:i] + [value_line] + lines[i + 1:]
    if value_line is None:
        return lines
    return lines[:eidx] + [value_line] + lines[eidx:]


def _value_of(line: str) -> str:
    m = re.match(r"^\s*[^=\s][^=]*=\s*(.*)$", line)
    return m.group(1) if m else ""


# ---------------------------------------------------------------------------
# Schnappschuss (Ist-Zustand -> Profil)
# ---------------------------------------------------------------------------
def _capture_ini(cfg) -> dict:
    lines = _read_ini_lines(cfg)
    sections = {name: _extract_section_text(lines, name)
                for name in RADIO_SECTIONS}
    mercury = {key: _find_key_line(lines, "mercury", key)
               for key in RADIO_MERCURY_KEYS}
    active_raw = (cfg.get("ports", "active", "") or "").strip()
    hamnet = {p.name for p in cfg.ports()
              if p.modem in ("hamnet", "hamnet-server")}
    radio = [n.strip() for n in active_raw.split(",")
             if n.strip() and n.strip().lower() not in hamnet]
    default_line = _find_key_line(lines, "ports", "default")
    default = _value_of(default_line).strip() if default_line else ""
    return {"sections": sections, "mercury": mercury,
            "ports": {"active": radio, "default": default}}


def _scrub_mycall(text: str) -> str:
    """Rufzeichen aus der direwolf.conf entfernen (gehoert nie ins Profil)."""
    pat = re.compile(r"^\s*MYCALL\s+.*$", re.IGNORECASE)
    return "\n".join(("MYCALL N0CALL" if pat.match(ln) else ln)
                     for ln in text.splitlines()) + "\n"


def _capture_file_text(path: Path, *, scrub_mycall: bool = False) -> Optional[str]:
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8", errors="replace")
    return _scrub_mycall(text) if scrub_mycall else text


def _capture_direwolf(cfg) -> dict:
    path = stationsetup.resolve_direwolf_path(cfg)
    return {"path": str(path),
            "text": _capture_file_text(path, scrub_mycall=True)}


def _capture_mercury(cfg) -> dict:
    path = stationsetup.resolve_mercury_path(cfg)
    return {"path": str(path), "text": _capture_file_text(path)}


def _fresh_cfg(cfg) -> Config:
    """Config frisch von der Platte; ``cfg`` kann ein veraltetes Abbild sein.

    ``activate``/``revert`` schreiben die gnos.ini direkt auf die Platte, ohne
    das uebergebene ``cfg``-Objekt zu aktualisieren.  Damit der Ist-Zustand
    beim Umschalten korrekt erfasst wird (insbesondere ``device.cat_port`` und
    ``ident``), wird hier neu eingelesen.
    """
    try:
        return Config(cfg.path)
    except Exception:
        return cfg


def _capture_device(cfg) -> dict:
    try:
        state = stationsetup.read_state(_fresh_cfg(cfg))
        cat = state.get("cat", {})
        civ = (cat.get("civ") or "").strip()
        cat_port = ""
        if civ:
            parsed = rigmode.parse_civ(civ)
            if parsed:
                cat_port = parsed[0]
        if not cat_port:
            cat_port = (cat.get("serial_port") or "").strip()
        ptt = state.get("ptt", {}) or {}
        audio = state.get("audio", {}) or {}
        method = (ptt.get("method") or "").strip()
        return {
            "cat_port": cat_port,
            "ptt_port": (ptt.get("serial_port") or "").strip(),
            "ptt_method": "cm108" if method == "cm108" else "",
            "ptt_hid": (ptt.get("hid_device") or "").strip()
            if method == "cm108" else "",
            "ptt_gpio": (ptt.get("gpio") or "").strip()
            if method == "cm108" else "",
            "audio": (audio.get("vhf_device") or audio.get("hf_device")
                      or "").strip(),
        }
    except Exception as exc:  # niemals einen Start verhindern
        _log.warning("could not read device metadata: %s", exc)
        return {"cat_port": "", "ptt_port": "", "ptt_method": "",
                "ptt_hid": "", "ptt_gpio": "", "audio": ""}


def _profile_name_from_state(state: dict) -> tuple[str, str]:
    """(Name, Hamlib-Modell) aus civ/rigctld-Modell, sonst Platzhalter."""
    model = (state.get("cat", {}).get("model") or "").strip()
    civ = (state.get("cat", {}).get("civ") or "").strip()
    if civ:
        parsed = rigmode.parse_civ(civ)
        if parsed and parsed[2] != rigmode.YAESU:
            entry = rigdetect.MODELS.get(parsed[2])
            if entry:
                return entry[0], str(entry[1])
    if model:
        m = stationsetup._model_by_id(model)
        if m:
            return m["name"], model
        return f"Hamlib model {model}", model
    return "Mein Funkgerät", model


# ---------------------------------------------------------------------------
# Identitaet eines Profils: {"name", "model", "civ_addr"}
# ---------------------------------------------------------------------------
def _model_short_name(model: str) -> str:
    """Kurzer Modellname (wie in der Erkennung), sonst RADIO_MODELS-Name."""
    try:
        short = rigdetect.HAMLIB_NAMES.get(int(model), "")
        if short:
            return short
    except (TypeError, ValueError):
        pass
    m = stationsetup._model_by_id(model)
    return m["name"] if m else ""


def _ident_for(model: str, civ_addr: str) -> dict:
    """``ident`` aus Hamlib-ID und CI-V-Adresse (name kurz, model, civ_addr)."""
    return {"name": _model_short_name(model),
            "model": str(model or "").strip(),
            "civ_addr": _check_profile_civ_addr(civ_addr)}


def _ident_from_civ(civ: str) -> Optional[dict]:
    """``ident`` aus einer ``civ``-Zeile (``COM1:19200:A2``), sonst ``None``."""
    civ = (civ or "").strip()
    if not civ:
        return None
    parsed = rigmode.parse_civ(civ)
    if parsed is None:
        return None
    addr = parsed[2]
    if addr == rigmode.YAESU:
        return {"name": "", "model": "", "civ_addr": "yaesu"}
    entry = rigdetect.MODELS.get(addr)
    if entry:
        return {"name": entry[0], "model": str(entry[1]),
                "civ_addr": f"{addr:02X}"}
    return {"name": "", "model": "", "civ_addr": f"{addr:02X}"}


def _ident_from_state(state: dict) -> dict:
    """``ident`` aus dem Stationszustand: zuerst ``civ``, sonst Modell-ID."""
    cat = state.get("cat", {}) or {}
    civ = (cat.get("civ") or "").strip()
    ident = _ident_from_civ(civ)
    if ident and ident.get("model"):
        return ident
    model = (cat.get("model") or "").strip()
    # Dummy/Net-rigctl sind Hamlib-Backends, keine physische Identitaet.
    if model in ("1", "2"):
        return {}
    if model:
        return _ident_for(model, (ident or {}).get("civ_addr", ""))
    return ident or {}


def _capture_ident(cfg) -> dict:
    """``ident`` des aktuell aktiven Geraets (frisch von der Platte)."""
    try:
        state = stationsetup.read_state(_fresh_cfg(cfg))
        return _ident_from_state(state)
    except Exception as exc:
        _log.warning("could not read identity: %s", exc)
        return {}


# ---------------------------------------------------------------------------
# Profil-Helfer
# ---------------------------------------------------------------------------
def _find_profile(data: dict, profile_id) -> Optional[dict]:
    for p in data.get("profiles", []):
        if p.get("id") == profile_id:
            return p
    return None


def _new_id(data: dict) -> str:
    ids = {p.get("id") for p in data.get("profiles", [])}
    n = 1
    while f"p{n}" in ids:
        n += 1
    return f"p{n}"


def _name_for_model(model: str) -> str:
    m = stationsetup._model_by_id(model)
    return m["name"] if m else "Mein Funkgerät"


# ---------------------------------------------------------------------------
# Neues Profil aus Setup-Angaben (nur radios.json, aktive Konfiguration bleibt)
# ---------------------------------------------------------------------------
def _current_ax25(cfg) -> tuple[str, str, str]:
    """(retry, t1_ms, tx_overhead_ms) des bisherigen Funk-Ports oder Vorgaben."""
    retry, t1, tx = "5", "8000", "1000"
    for p in cfg.ports():
        if p.modem in ("direwolf", "auto", "ax25"):
            retry, t1, tx = str(p.retry), str(p.t1_ms), str(p.tx_overhead_ms)
            break
    return retry, t1, tx


# Schluessel aus dem bisherigen Funk-Port-Abschnitt, die ein neues Profil
# mituebernimmt (nur wenn sie dort wirklich gesetzt sind).
_INHERIT_KEYS = ("beacon_enabled", "beacon_interval", "beacon_text",
                 "paclen", "maxframe", "t3_ms")

# Verbotene Zeichen in Werten, die in INI/Conf landen (wie stationsetup).
_FORBIDDEN_CHARS = set("\r\n\x00;\"'`$|&<>")


def _append_inherited(lines: list[str], extra: Optional[dict]) -> list[str]:
    """Haengt uebernommene Schluessel in fester Reihenfolge an den Abschnitt."""
    out = list(lines)
    for key in _INHERIT_KEYS:
        line = (extra or {}).get(key)
        if line is not None:
            out.append(line)
    return out


def _inherit_radio_keys(cfg) -> dict[str, str]:
    """Im bisherigen Funk-Port-Abschnitt gesetzte Schluessel -> Zeile."""
    lines = _read_ini_lines(cfg)
    hamnet = {p.name for p in cfg.ports()
              if p.modem in ("hamnet", "hamnet-server")}
    active_raw = (cfg.get("ports", "active", "") or "").strip()
    radio_names = [n.strip() for n in active_raw.split(",")
                   if n.strip() and n.strip().lower() not in hamnet]
    out: dict[str, str] = {}
    for name in radio_names:
        for key in _INHERIT_KEYS:
            if key in out:
                continue
            line = _find_key_line(lines, f"port:{name}", key)
            if line is not None:
                out[key] = line
    return out


def _check_profile_text(value, field: str) -> str:
    """Textfelder streng pruefen: keine Zeilenumbrueche/Steuer-/Sonderzeichen."""
    text = str(value or "").strip()
    if any(ch in _FORBIDDEN_CHARS for ch in text):
        raise ValueError(f"{field} contains forbidden characters")
    return text


def _check_profile_baud(value, field: str) -> str:
    text = str(value or "").strip()
    if not text.isdigit() or int(text) <= 0:
        raise ValueError(f"{field} must be a positive baud rate")
    return text


def _check_profile_civ_addr(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if text.lower() == "yaesu":
        return "yaesu"
    if not re.fullmatch(r"[0-9A-Fa-f]{2}", text):
        raise ValueError("civ_addr must be a two-digit hex address or 'yaesu'")
    return text.upper()


def _vhf_section(civ: str, dw_path: Path, baud: str, retry: str,
                 t1: str, tx: str, extra: Optional[dict] = None,
                 rig: str = "") -> str:
    lines = [
        "[port:vhf]",
        "modem = direwolf",
        "host = 127.0.0.1",
        "kiss_port = 8001",
        "autostart = yes",
        f"command = {stationsetup._direwolf_cmd_for(dw_path)}",
        f"baud = {baud}",
        f"t1_ms = {t1}",
        f"retry = {retry}",
        f"tx_overhead_ms = {tx}",
    ]
    if civ:
        lines.append(f"civ = {civ}")
    if rig:
        lines.append(f"rig = {rig}")
    lines = _append_inherited(lines, extra)
    return "\n".join(lines) + "\n"


def _hf_section(civ: str, extra: Optional[dict] = None,
                rig: str = "") -> str:
    lines = [
        "[port:hf]",
        "modem = mercury",
        "host = 127.0.0.1",
        "port = 8300",
        "broadcast_port = 8100",
    ]
    if civ:
        lines.append(f"civ = {civ}")
    if rig:
        lines.append(f"rig = {rig}")
    lines = _append_inherited(lines, extra)
    return "\n".join(lines) + "\n"


def _mercury_devices(mercury_path) -> dict:
    """Soundkarten, wie Mercury sie sieht (``mercury -z``).

    Rueckgabe ``{"capture": [(name, id)], "playback": [(name, id)]}``;
    bei Fehlern leere Listen.  Windows braucht die Kennung aus dieser
    Liste - die Nummern von Direwolf (``ADEVICE 0 0``) gelten dort nicht."""
    out = {"capture": [], "playback": []}
    try:
        res = subprocess.run([str(mercury_path), "-z"], capture_output=True,
                             text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return out
    kind = ""
    for line in (res.stdout or "").splitlines():
        low = line.strip().lower()
        if low.startswith("playback devices"):
            kind = "playback"
            continue
        if low.startswith("capture devices"):
            kind = "capture"
            continue
        m = re.search(r"name:\s*'([^']*)'.*?id:\s*'([^']*)'", line)
        if m and kind:
            out[kind].append((m.group(1), m.group(2)))
    return out


def _card_token(name: str) -> str:
    """Kartenname ohne Rolle: "Mikrofon (USB Audio CODEC )" -> "usb audio codec"."""
    inner = name.partition("(")[2].rstrip(" )")
    return (inner or name).strip().lower()


def _pick_mercury_device(items: list, want_name: str) -> tuple:
    """(Name, Kennung) der passenden Karte; sonst ("", "")."""
    if not items:
        return "", ""
    token = _card_token(want_name) if want_name else ""
    if token:
        for name, dev_id in items:
            if _card_token(name) == token:
                return name, dev_id
    for name, dev_id in items:
        if "usb audio codec" in name.lower() or "usb audio" in name.lower():
            return name, dev_id
    return "", ""


def _mercury_ini_text(audio: str, ptt_port: str, ptt_line: str,
                      audio_name: str = "", mercury_path=None,
                      rig: str = "", ptt_method: str = "",
                      ptt_hid: str = "", ptt_gpio: str = "3") -> str:
    parts = (audio or "").split()
    pair = len(parts) == 2 and all(p.isdigit() for p in parts)
    in_dev = parts[0] if pair else (audio or "default")
    out_dev = parts[1] if pair else (audio or "default")
    in_name = out_name = ""
    if os.name == "nt":
        # Windows: Mercury kennt die Direwolf-Nummern nicht, es braucht die
        # Kennung aus "mercury -z" (Name zusaetzlich als Rueckfall)
        devs = _mercury_devices(mercury_path) if mercury_path else {}
        in_name, in_id = _pick_mercury_device(devs.get("capture", []), audio_name)
        out_name, out_id = _pick_mercury_device(devs.get("playback", []), audio_name)
        in_dev, out_dev = in_id, out_id
    lines = [
        "; created by gnos-ng radio profile",
        "[main]",
        f"sound_system = {'wasapi' if os.name == 'nt' else 'alsa'}",
        f"input_device = {in_dev}",
        f"output_device = {out_dev}",
    ]
    if in_name:
        lines.append(f"input_device_name = {in_name}")
    if out_name:
        lines.append(f"output_device_name = {out_name}")
    lines += [
        "capture_channel = left",
        "arq_tcp_base_port = 8300",
        "broadcast_tcp_port = 8100",
        "verbose = true",
        "",
        "[ptt]",
    ]
    if ptt_method == "cm108":
        lines.append("method = cm108")
        if os.name != "nt":
            lines.append(f"device = {ptt_hid}")
        lines.append(f"cm108_gpio = {ptt_gpio}")
    else:
        lines.append(f"method = {'serial' if ptt_port or not rig else 'hamlib'}")
        if ptt_port:
            lines.append(f"device = {ptt_port}")
            lines.append(f"line = {ptt_line.lower()}")   # Mercury kennt nur rts/dtr/both
        elif rig:
            lines.append("hamlib_model = 2")
            lines.append(f"device = {rig}")
    lines += ["", "[audio]", "tx_gain_db = -6.0", "", "[arq]",
              "call_max_s = 300", ""]
    return "\n".join(lines) + "\n"


def _direwolf_text(audio: str, baud: str, ptt_port: str, ptt_line: str,
                   model: str, cat_port: str, cat_baud: str,
                   ptt_method: str = "", ptt_hid: str = "",
                   ptt_gpio: str = "3", cm108_usb_path: str = "") -> str:
    adevice = audio or ("0" if os.name == "nt" else "default")
    if ptt_method == "cm108":
        ptt = f"PTT CM108 {ptt_gpio} {ptt_hid}"
        if os.name != "nt" and cm108_usb_path:
            ptt = f"# GNOS-CM108 usb={cm108_usb_path}\n{ptt}"
    elif ptt_port:
        ptt = f"PTT {ptt_port} {ptt_line}"
    elif network_cat_address(cat_port):
        ptt = f"PTT RIG 2 {cat_port}"
    elif os.name != "nt" and model and cat_port:
        ptt = f"PTT RIG {model} {cat_port} {cat_baud}"
    else:
        ptt = "# VOX: no PTT line"
    txtail = "50" if (os.name != "nt" and stationsetup._is_vm_linux()) else "10"
    lines = [
        "# created by gnos-ng radio profile",
        f"ADEVICE {adevice}",
        "ACHANNELS 1",
        "MYCALL N0CALL",
        "CHANNEL 0",
        f"MODEM {baud}",
        "FX25TX 16",
        ptt,
        "KISSPORT 8001",
        "AGWPORT 0",
        "TXDELAY 60",
        f"TXTAIL {txtail}",
        "SLOTTIME 20",
        "PERSIST 35",
        "DWAIT 45",
        "",
    ]
    return "\n".join(lines) + "\n"


def add_profile(cfg, name: str, setup: dict) -> dict:
    """Erzeugt ein neues Profil **nur** in radios.json.

    ``setup``: ``model`` (Hamlib-ID), ``cat_port``, ``cat_baud``, ``civ_addr``
    (``"A2"`` oder ``"yaesu"``), ``ptt_port``, ``ptt_line`` (``"DTR"``/
    ``"RTS"``), ``audio`` (ALSA-ID bzw. Windows ``"<ein> <aus>"``),
    ``audio_name``, ``band`` (``"vhf"``/``"hf"``), ``ax25_baud``
    (``"2400"``/``"1200"``).  Kein rigctld: der Port-Abschnitt bekommt
    ``civ``, ``rig`` bleibt leer.  Die aktive Konfiguration bleibt unberuehrt.
    """
    data = _load(cfg)
    if data is None:
        data = {"version": _VERSION, "active": None, "previous": None,
                "profiles": [], "trial": None}

    model = str(setup.get("model", "") or "").strip()
    no_cat = str(setup.get("ptt_method", "") or "").strip().lower() == "cm108"
    if no_cat and not model:
        pass   # Funkgeraet ohne CAT (CM108-PTT): kein Hamlib-Modell noetig
    elif not re.fullmatch(r"[0-9]{1,6}", model) or int(model) <= 0:
        raise ValueError("model must be an ASCII Hamlib number from 1 to 999999")
    band = str(setup.get("band", "vhf") or "vhf").strip().lower()
    if band not in ("vhf", "hf"):
        raise ValueError("band must be 'vhf' or 'hf'")
    cat_port = _check_profile_text(setup.get("cat_port", ""), "cat_port")
    rig_addr = cat_port if network_cat_address(cat_port) else ""
    cat_baud = ("" if rig_addr else
                _check_profile_baud(setup.get("cat_baud", "19200"), "cat_baud"))
    civ_addr = _check_profile_civ_addr(setup.get("civ_addr", ""))
    ptt_port = _check_profile_text(setup.get("ptt_port", ""), "ptt_port")
    ptt_line = str(setup.get("ptt_line", "RTS") or "RTS").strip().upper()
    if ptt_line not in ("RTS", "DTR"):
        ptt_line = "RTS"
    ptt_method = str(setup.get("ptt_method", "") or "").strip().lower()
    if ptt_method not in ("", "cat", "serial", "vox", "cm108"):
        raise ValueError("ptt_method must be 'cat', 'serial', 'vox' or 'cm108'")
    ptt_hid = str(setup.get("ptt_hid", "") or "").strip()
    if ptt_method == "cm108" and (not ptt_hid
                                  or not stationsetup._valid_hid(ptt_hid, None)):
        raise ValueError("ptt_hid must be a valid CM108 HID device path")
    ptt_gpio = str(setup.get("ptt_gpio", "3") or "3").strip()
    if not ptt_gpio.isdigit() or not (1 <= int(ptt_gpio) <= 8):
        raise ValueError("ptt_gpio must be 1-8")
    ptt_hid_usb_path = ("" if os.name == "nt" else
                        _check_profile_text(setup.get("ptt_hid_usb_path", ""),
                                            "ptt_hid_usb_path"))
    audio = _check_profile_text(setup.get("audio", ""), "audio")
    audio_name = _check_profile_text(setup.get("audio_name", ""), "audio_name")
    baud = str(setup.get("ax25_baud", "2400") or "2400").strip()
    if baud not in ("1200", "2400"):
        baud = "2400"
    name = _check_profile_text(name, "name")

    if band == "hf" and not ptt_port and not rig_addr and ptt_method != "cm108":
        raise ValueError("band 'hf' requires a ptt_port")

    civ = (f"{cat_port}:{cat_baud}:{civ_addr}"
           if (cat_port and civ_addr and not rig_addr) else "")
    retry, t1, tx = _current_ax25(cfg)
    inherited = _inherit_radio_keys(cfg)
    dw_path = stationsetup.resolve_direwolf_path(cfg)
    mc_path = stationsetup.resolve_mercury_path(cfg)

    sections = {n: None for n in RADIO_SECTIONS}
    if band == "hf":
        sections["port:hf"] = _hf_section(civ, inherited, rig=rig_addr)
        mercury = {
            "transport": "transport = vara-arq",
            "autostart": "autostart = yes",
            "command": f"command = {stationsetup._mercury_cmd_for(mc_path)}",
            "shutdown_process": "shutdown_process = no",
            "shutdown_match": "shutdown_match = ",
        }
        dw = {"path": str(dw_path), "text": None}
        mc = {"path": str(mc_path),
              "text": _mercury_ini_text(audio, ptt_port, ptt_line,
                                        audio_name, mc_path, rig=rig_addr,
                                        ptt_method=ptt_method,
                                        ptt_hid=ptt_hid, ptt_gpio=ptt_gpio)}
    else:
        sections["port:vhf"] = _vhf_section(civ, dw_path, baud, retry, t1, tx,
                                             inherited, rig=rig_addr)
        mercury = {
            "transport": "transport = none",
            "autostart": "autostart = no",
            "command": "command = ",
            "shutdown_process": "shutdown_process = no",
            "shutdown_match": "shutdown_match = ",
        }
        dw = {"path": str(dw_path),
              "text": _direwolf_text(audio, baud, ptt_port, ptt_line,
                                     model, cat_port, cat_baud,
                                     ptt_method=ptt_method, ptt_hid=ptt_hid,
                                     ptt_gpio=ptt_gpio,
                                     cm108_usb_path=ptt_hid_usb_path)}
        mc = {"path": str(mc_path), "text": None}

    profile = {
        "id": _new_id(data),
        "name": name or _name_for_model(model),
        "model": model,
        "ident": _ident_for(model, civ_addr),
        "created": time.time(),
        "device": {"cat_port": cat_port, "ptt_port": ptt_port,
                   "ptt_method": "cm108" if ptt_method == "cm108" else "",
                   "ptt_hid": ptt_hid if ptt_method == "cm108" else "",
                   "ptt_gpio": ptt_gpio if ptt_method == "cm108" else "",
                   "audio": audio or audio_name,
                   **({"shared": True} if rig_addr else {})},
        "ini": {"sections": sections, "mercury": mercury,
                "ports": {"active": [band], "default": band}},
        "direwolf": dw,
        "mercury_ini": mc,
    }
    data["profiles"].append(profile)
    _save(cfg, data)
    _log.info("radio profile: created id=%r name=%r model=%s CAT=%r cat_baud=%s address=%r "
              "PTT=%r line=%r ptt_method=%r ptt_hid=%r ptt_gpio=%r audio=%r band=%r ax25_baud=%s",
              profile["id"], profile["name"], model, cat_port, cat_baud, civ_addr,
              ptt_port, ptt_line, ptt_method, ptt_hid, ptt_gpio,
              audio or audio_name, band, baud)
    return profile


# ---------------------------------------------------------------------------
# Aktivieren, bestaetigen, zurueck
# ---------------------------------------------------------------------------
def _set_mycall(text: str, call: str) -> str:
    pat = re.compile(r"^\s*MYCALL\s+.*$", re.IGNORECASE)
    lines = text.splitlines()
    out = []
    replaced = False
    for ln in lines:
        if pat.match(ln):
            out.append(f"MYCALL {call}")
            replaced = True
        else:
            out.append(ln)
    if not replaced:
        out.append(f"MYCALL {call}")
    return "\n".join(out) + "\n"


def _hamnet_entries(cfg) -> list[str]:
    return [p.name for p in cfg.ports()
            if p.modem in ("hamnet", "hamnet-server")]


def _build_ini_text(cfg, profile: dict, hamnet: list[str]) -> str:
    lines = _read_ini_lines(cfg)
    for name in RADIO_SECTIONS:
        lines = _remove_section(lines, name)
    for name in RADIO_SECTIONS:
        block = profile["ini"]["sections"].get(name)
        if block:
            lines = _append_section(lines, block)
    for key in RADIO_MERCURY_KEYS:
        lines = _set_section_key(lines, "mercury", key,
                                 profile["ini"]["mercury"].get(key))
    ports = profile["ini"]["ports"]
    default = (ports.get("default") or "").strip()
    lines = _set_section_key(lines, "ports", "default",
                             f"default = {default}" if default else None)
    radio = [n for n in ports.get("active", []) if n]
    merged = list(radio) + [h for h in hamnet if h not in radio]
    if merged:
        lines = _set_section_key(lines, "ports", "active",
                                 f"active = {', '.join(merged)}")
    else:
        lines = _set_section_key(lines, "ports", "active", None)
    return "\n".join(lines) + "\n"


def _build_changes(cfg, profile: dict) -> dict:
    """Dateipfade -> neuer Inhalt (nur Dateien, die das Profil setzt)."""
    changes = {Path(cfg.path): _build_ini_text(cfg, profile,
                                               _hamnet_entries(cfg))}
    dw = profile.get("direwolf") or {}
    if dw.get("text") is not None:
        changes[Path(dw["path"])] = _set_mycall(dw["text"], cfg.local_call)
    mc = profile.get("mercury_ini") or {}
    if mc.get("text") is not None:
        changes[Path(mc["path"])] = mc["text"]
    return changes


def _read_text_or_none(path: Path) -> Optional[str]:
    if Path(path).is_file():
        return Path(path).read_text(encoding="utf-8", errors="replace")
    return None


def _write_files_atomic(changes: dict, previous: dict) -> None:
    """Schreibt alle Dateien atomar; schlaegt eine fehl, alles zuruecksetzen."""
    written: list[Path] = []
    try:
        for raw, text in changes.items():
            path = Path(raw)
            stationsetup._atomic_write(path, text)
            written.append(path)
    except BaseException:
        _log.exception("radio profile: write failed path=%s; rolling back %s file(s)",
                       path, len(written))
        for path in written:
            old = previous.get(path)
            try:
                if old is None:
                    if path.exists():
                        path.unlink()
                else:
                    stationsetup._atomic_write(path, old)
            except Exception:
                _log.exception("rollback failed for %s", path)
        raise


def _commit_profile(cfg, data: dict, profile: dict) -> None:
    """Konfiguration und Profilstatus gemeinsam schreiben, JSON zuletzt.

    Auch ein Fehler beim Speichern des Probebetriebs muss die zuvor
    geschriebenen Konfigurationsdateien zuruecksetzen.
    """
    changes = _build_changes(cfg, profile)
    changes[radios_path(cfg)] = json.dumps(data, indent=2,
                                          ensure_ascii=False) + "\n"
    previous = {p: _read_text_or_none(p) for p in changes}
    _log.info("radio profile: commit active=%r files=%r trial=%r",
              data.get("active"), [str(p) for p in changes], data.get("trial"))
    _write_files_atomic(changes, previous)
    _log.info("radio profile: commit complete active=%r", data.get("active"))


def _update_profile_from_current(cfg, data: dict, profile_id) -> None:
    """Ist-Zustand in das bisher aktive Profil zurueckschreiben."""
    profile = _find_profile(data, profile_id)
    if profile is None:
        return
    profile["ini"] = _capture_ini(cfg)
    profile["direwolf"] = _capture_direwolf(cfg)
    profile["mercury_ini"] = _capture_mercury(cfg)
    # Das Geraet eines Profils steht fest (Assistent oder "Geraet zuordnen").
    # Der Ist-Zustand darf es nicht ueberschreiben: beim Zurueckschreiben kann
    # ein anderes Geraet am Rechner haengen, sonst traegt das Profil spaeter
    # das falsche Geraet (Befund Pi 11.12.: Profil IC-7610 mit ident IC-9700).
    if not (profile.get("ident") or {}).get("model"):
        profile["device"] = _capture_device(cfg)
        profile["ident"] = _capture_ident(cfg)


def activate(cfg, profile_id) -> bool:
    """Schaltet auf ``profile_id`` um; gibt ``True`` (Neustart noetig) zurueck.

    1) Ist-Zustand ins bisher aktive Profil zurueckschreiben (Handaenderungen
       bleiben erhalten), 2) Zielprofil und ``trial`` vorbereiten,
       3) Konfiguration und Profilstatus schreiben (Fehler: alles zurueck).
    """
    data = _load(cfg)
    if data is None:
        raise ValueError("no radio profiles (radios.json missing)")
    target = _find_profile(data, profile_id)
    if target is None:
        raise ValueError(f"unknown radio profile {profile_id!r}")

    _log.info("radio profile: activate from=%r to=%r name=%r model=%r ident=%r device=%r",
              data.get("active"), profile_id, target.get("name"), target.get("model"),
              target.get("ident"), target.get("device"))

    # Laeuft noch ein unbestaetigter Probebetrieb, bleibt das zuletzt
    # BESTAETIGTE Profil der Rueckfall; der Ist-Zustand (das noch nicht
    # bestaetigte Trial-Profil) wird dann nirgends hineingeschrieben.
    trial = data.get("trial")
    if trial and _find_profile(data, trial.get("from")) is not None:
        confirmed = trial.get("from")
    else:
        confirmed = data.get("active")
        if confirmed and _find_profile(data, confirmed) is not None:
            _update_profile_from_current(cfg, data, confirmed)
        else:
            # Station bisher ohne Funkgeraet: Ist-Zustand als eigenes Profil
            # sichern, sonst gaebe es keinen Rueckweg.
            confirmed = _new_id(data)
            data["profiles"].insert(0, {
                "id": confirmed, "name": "Ohne Funkgerät", "model": "",
                "ident": {}, "created": time.time(),
                "device": _capture_device(cfg),
                "ini": _capture_ini(cfg), "direwolf": _capture_direwolf(cfg),
                "mercury_ini": _capture_mercury(cfg)})

    data["previous"] = confirmed
    data["active"] = profile_id
    data["trial"] = {"from": confirmed, "to": profile_id,
                     "deadline": None, "boots": 0}
    _commit_profile(cfg, data, target)
    return True


def confirm(cfg) -> bool:
    """Bestatigt den laufenden Probebetrieb (``trial`` wird aufgehoben)."""
    data = _load(cfg)
    if not data or not data.get("trial"):
        return False
    data["trial"] = None
    _save(cfg, data)
    _log.info("radio profile: trial confirmed active=%r", data.get("active"))
    return True


def _revert_trial(cfg, data: dict, trial: dict) -> bool:
    from_id = trial.get("from")
    to_id = trial.get("to")
    _log.info("radio profile: reverting trial from=%r to=%r deadline=%r",
              to_id, from_id, trial.get("deadline"))
    profile = _find_profile(data, from_id)
    if profile is None:
        data["trial"] = None
        _save(cfg, data)
        return False
    data["active"] = from_id
    data["previous"] = to_id
    data["trial"] = None
    _commit_profile(cfg, data, profile)
    return True


def revert(cfg) -> bool:
    """Sofort zurueck zu ``trial.from`` bzw. ``previous``."""
    data = _load(cfg)
    if not data:
        return False
    trial = data.get("trial")
    if trial:
        return _revert_trial(cfg, data, trial)
    prev = data.get("previous")
    if prev and prev != data.get("active") and _find_profile(data, prev) is not None:
        _log.info("radio profile: manual revert from=%r to=%r", data.get("active"), prev)
        data["previous"] = data.get("active")
        data["active"] = prev
        data["trial"] = None
        _commit_profile(cfg, data, _find_profile(data, prev))
        return True
    return False


def tick(cfg, now: float) -> bool:
    """``True``, wenn die Frist abgelaufen ist und zurueckgesetzt wurde."""
    data = _load(cfg)
    if not data:
        return False
    trial = data.get("trial")
    if not trial:
        return False
    deadline = trial.get("deadline")
    if deadline is None or now < deadline:
        return False
    return _revert_trial(cfg, data, trial)


def on_startup(cfg_path) -> Optional[str]:
    """Vor dem Oeffnen der Ports aufrufen; liefert eine Meldung beim Rueckfall.

    Bei laufendem ``trial``: ``boots += 1``; ab dem zweiten Start ohne
    Bestaetigung (z. B. nach Absturz) oder nach abgelaufener Frist wird
    zurueckgesetzt.  Beim ersten Start wird die Frist (jetzt + 300 s) gesetzt.
    Kaputte radios.json werden ignoriert (nur Logmeldung, nie Absturz).
    """
    data = _load_from_path(cfg_path)
    if not data:
        return None
    trial = data.get("trial")
    if not trial:
        return None
    boots = int(trial.get("boots", 0) or 0) + 1
    trial["boots"] = boots
    deadline = trial.get("deadline")
    now = time.time()
    if boots >= 2 or (deadline is not None and now >= deadline):
        return _revert_startup(data, cfg_path, trial)
    trial["deadline"] = now + TRIAL_SECONDS
    _log.info("radio profile: trial startup active=%r fallback=%r boots=%s deadline=%.3f",
              data.get("active"), trial.get("from"), boots, trial["deadline"])
    _save_from_path(cfg_path, data)
    return None


def _revert_startup(data: dict, cfg_path, trial: dict) -> Optional[str]:
    from_id = trial.get("from")
    to_id = trial.get("to")
    _log.warning("radio profile: startup fallback from=%r to=%r boots=%r deadline=%r",
                 to_id, from_id, trial.get("boots"), trial.get("deadline"))
    profile = _find_profile(data, from_id)
    if profile is None:
        data["trial"] = None
        _save_from_path(cfg_path, data)
        return None
    cfg = Config(cfg_path)
    data["active"] = from_id
    data["previous"] = to_id
    data["trial"] = None
    try:
        _commit_profile(cfg, data, profile)
    except Exception as exc:
        _log.warning("radio trial revert failed, retrying next start: %s", exc)
        return None
    return (f"radio profile trial not confirmed - reverted to "
            f"{profile.get('name', from_id)}")


# ---------------------------------------------------------------------------
# Erstes Profil und Verwaltung
# ---------------------------------------------------------------------------
def ensure_initial_profile(cfg) -> bool:
    """Legt das erste Profil aus dem Ist-Zustand an (nur radios.json).

    Veraendert **keine** andere Datei.  Liefert ``True``, wenn angelegt.
    """
    if radios_path(cfg).is_file():
        return False
    if not any(p.modem in ("mercury", "direwolf", "ax25", "auto")
               for p in cfg.ports()):
        return False
    try:
        state = stationsetup.read_state(cfg)
        name, model = _profile_name_from_state(state)
        ident = _ident_from_state(state)
    except Exception as exc:
        _log.warning("could not read state for initial profile: %s", exc)
        name, model = "Mein Funkgerät", ""
        ident = {}
    profile = {
        "id": "p1",
        "name": name,
        "model": model,
        "ident": ident,
        "created": time.time(),
        "device": _capture_device(cfg),
        "ini": _capture_ini(cfg),
        "direwolf": _capture_direwolf(cfg),
        "mercury_ini": _capture_mercury(cfg),
    }
    data = {"version": _VERSION, "active": "p1", "previous": None,
            "profiles": [profile], "trial": None}
    _save(cfg, data)
    return True


def list_profiles(cfg) -> list[dict]:
    """Alle Profile (Liste der Profil-Dicts)."""
    data = _load(cfg)
    return list(data["profiles"]) if data else []


def rename_profile(cfg, profile_id, name: str) -> None:
    """Benennt ein Profil um."""
    data = _load(cfg)
    if data is None:
        raise ValueError("no radio profiles")
    profile = _find_profile(data, profile_id)
    if profile is None:
        raise ValueError(f"unknown radio profile {profile_id!r}")
    profile["name"] = str(name).strip()
    _save(cfg, data)


def set_ident(cfg, profile_id, name: str, model: str, civ_addr: str) -> None:
    """Kennzeichnet die Identitaet eines Profils (Name, Hamlib-ID, CI-V-Adresse).

    Dient dem Betreiber, ein altes Profil ohne ``ident`` zuzuordnen (z. B.
    "Ist das Ihr aktuelles Geraet IC-9700?").  Die aktive Konfiguration bleibt
    unveraendert.
    """
    data = _load(cfg)
    if data is None:
        raise ValueError("no radio profiles")
    profile = _find_profile(data, profile_id)
    if profile is None:
        raise ValueError(f"unknown radio profile {profile_id!r}")
    profile["ident"] = {
        "name": _check_profile_text(name, "name"),
        "model": str(model or "").strip(),
        "civ_addr": _check_profile_civ_addr(civ_addr),
    }
    _save(cfg, data)
    _log.info("radio profile: identity assigned profile=%r ident=%r device=%r",
              profile_id, profile["ident"], profile.get("device"))


def revert_target(cfg) -> Optional[dict]:
    """Profil, zu dem :func:`revert` zurueckwechseln wuerde, oder ``None``."""
    data = _load(cfg)
    if not data:
        return None
    trial = data.get("trial")
    if trial:
        return _find_profile(data, trial.get("from"))
    prev = data.get("previous")
    if prev and prev != data.get("active"):
        return _find_profile(data, prev)
    return None


def network_cat_address(device: str):
    """Netzwerk-CAT klar von seriellen Pfaden/COM-Ports trennen."""
    value = str(device or "").strip()
    if ":" not in value or "/" in value or "\\" in value or re.match(r"(?i)^COM\d", value):
        return None
    from .cat import parse_rig
    address = parse_rig(value)
    if address:
        return address[0].strip("[]"), address[1]
    return None


def cat_port_present(device: str) -> bool:
    """Billige Pruefung, ob der CAT-Anschluss ueberhaupt da ist (kein Proben).

    Unter Windows gilt das auch fuer CM108-HID-Pfade (``\\\\?\\hid#...``),
    die dort als PTT-Geraet dienen und nicht als COM-Port vorkommen.
    """
    device = (device or "").strip()
    if not device:
        return False
    if os.name == "nt":
        try:
            ports = {p.get("device", "").upper()
                     for p in stationsetup._detect_windows_serial()}
        except Exception:
            ports = set()
        if device.upper() in ports:
            return True
        try:
            hids = {h.get("device") for h in stationsetup._detect_windows_hid()}
        except Exception:
            hids = set()
        return device in hids
    return os.path.exists(device)


def _port_key(device: str) -> str:
    """Vergleichsschluessel fuer serielle Geraete (COM gross, Pfad real)."""
    value = (device or "").strip()
    if not value:
        return ""
    if os.name == "nt" or re.match(r"(?i)^COM\d+$", value):
        return value.upper()
    try:
        return os.path.realpath(value)
    except OSError:
        return value


def cat_port_used_by_ports(profile: Optional[dict], ports) -> bool:
    """``True``, wenn der CAT-Port des Profils in ``ports`` enthalten ist."""
    device = (profile or {}).get("device") or {}
    key = _port_key(device.get("cat_port", ""))
    if not key:
        return False
    return any(key == _port_key(p) for p in (ports or ()))


def own_modem_ptt_ports(cfg, port_objects) -> list[str]:
    """Serielle PTT-Ports, die laufende eigene Modems dauerhaft offen halten.

    Direwolf und Mercury oeffnen ihren seriellen PTT-Port beim Start und
    lassen ihn bis zum Ende offen.  Unter Windows ist dieser Port dann
    exklusiv belegt; die Hintergrundpruefung darf ihn nicht als CAT probieren.
    Es werden nur laufende Ports und die tatsaechlich konfigurierten
    PTT-Wege gelesen, nie Dateien oder Einstellungen geaendert.
    """
    running = [p for p in (port_objects or ())
               if getattr(p, "running", False)]
    if not running:
        return []
    modems = {str(getattr(p, "effective_modem", "") or "").lower()
              for p in running}
    held: list[str] = []
    if "direwolf" in modems:
        try:
            path = stationsetup.resolve_direwolf_path(cfg)
            info = stationsetup._parse_direwolf_conf(path)
            ptt, _rig = stationsetup._ptt_from_direwolf(info.get("ptt", ""))
            if ptt.get("method") == "serial":
                port = (ptt.get("serial_port") or "").strip()
                if port:
                    held.append(port)
        except Exception as exc:
            _log.debug("own modem PTT (direwolf) not readable: %s", exc)
    if "mercury" in modems:
        try:
            path = stationsetup.resolve_mercury_path(cfg)
            info = stationsetup._parse_mercury_ini(path)
            ptt = stationsetup._ptt_from_mercury(info)
            if ptt.get("method") == "serial":
                port = (ptt.get("serial_port") or "").strip()
                if port and port not in held:
                    held.append(port)
        except Exception as exc:
            _log.debug("own modem PTT (mercury) not readable: %s", exc)
    return held


def background_check(cfg, quick: bool = True, busy_ports=()) -> dict:
    """Ergebnis der Hintergrundpruefung des aktiven Profils (kein Alarm ohne ident).

    Liefert ``{"expected", "found" (Namen), "found_models", "ok", "unknown"}``.
    ``unknown`` = kein ``ident`` oder belegte Ports (dann nicht bewerten).
    Nur der Anschluss des aktiven Profils wird bewertet. Ohne CAT-Antwort
    an einem vorhandenen Port bleibt das Ergebnis unbekannt (z. B. belegt).
    Mit ``quick`` wird unter Linux nicht gesucht, solange der CAT-Anschluss
    des Profils noch da ist (der ``by-id``-Pfad nennt Modell und Seriennummer);
    erst wenn er fehlt, wird wirklich gesucht.  Unter Windows heissen die
    Anschluesse immer COM1/COM2, dort wird immer gesucht.  ``busy_ports``
    nennt Ports, die die eigenen laufenden Modems (PTT) offen halten; sie
    werden nicht geoeffnet und ergeben ``cat_port_used_by_own_modem``.
    """
    started = time.monotonic()
    data = _load(cfg)
    active = _find_profile(data, data.get("active")) if data else None
    ident = (active or {}).get("ident") or {}
    model = str(ident.get("model") or "").strip()
    expected = ident.get("name") or model
    device = (active or {}).get("device") or {}
    cat = device.get("cat_port", "")
    profile_id = (active or {}).get("id")
    _log.info("radio check: start profile=%r name=%r expected=%r model=%s "
              "address=%r CAT=%r PTT=%r audio=%r quick=%s", profile_id,
              (active or {}).get("name"), expected, model, ident.get("civ_addr"),
              cat, device.get("ptt_port"), device.get("audio"), quick)

    def result(reason, found=(), unknown=False):
        names = [r.get("name", "") for r in found]
        models = [str(r.get("model") or "") for r in found]
        ok = not unknown and model in models
        emit = _log.info if ok or unknown else _log.warning
        emit("radio check: result profile=%r CAT=%r expected_model=%s "
             "found_models=%r found_names=%r ok=%s unknown=%s reason=%s elapsed=%.3fs",
             profile_id, cat, model, models, names, ok, unknown, reason,
             time.monotonic() - started)
        return {"expected": expected, "found": names, "found_models": models,
                "ok": ok, "unknown": unknown, "reason": reason,
                "profile_id": profile_id, "cat_port": cat}

    if not model:
        return result("no_profile_identity", unknown=True)
    if device.get("ptt_method") == "cm108":
        hid = device.get("ptt_hid", "")
        if not hid or not cat_port_present(hid):
            return result("cm108_ptt_device_missing")
    network = network_cat_address(cat)
    if network:
        from .cat import RigctldClient, CatError
        try:
            frequency = RigctldClient(*network, timeout=2).frequency()
            _log.info("radio check: network CAT=%r frequency=%s Hz; physical model not verified",
                      cat, frequency)
            return result("network_cat_responding", unknown=True)
        except CatError as exc:
            _log.info("radio check: network CAT=%r unavailable: %s", cat, exc)
            return result("network_cat_unavailable", unknown=True)
    if model in ("1", "2"):
        return result("hamlib_backend_without_physical_identity", unknown=True)
    if quick and os.name != "nt":
        if cat and "/by-id/" in cat and cat_port_present(cat):
            return result("stable_device_path_present", [{"name": expected, "model": model}])
    if not cat:
        return result("no_cat_port_configured", unknown=True)
    if cat_port_used_by_ports(active, busy_ports):
        return result("cat_port_used_by_own_modem", unknown=True)
    try:
        from . import radiodetect
        res = radiodetect.scan(devices=[cat])
    except Exception:
        _log.exception("radio check: scan failed profile=%r CAT=%r", profile_id, cat)
        return result("scan_exception", unknown=True)
    warnings = res.get("warnings") or []
    if any("in use" in str(w) for w in warnings):
        _log.info("radio check: scan warnings profile=%r warnings=%r", profile_id, warnings)
        return result("cat_port_busy", unknown=True)
    found = res.get("radios", [])
    if not found and cat_port_present(cat):
        return result("port_present_without_cat_response", unknown=True)
    if not found:
        return result("cat_port_missing")
    return result("model_matches" if model in [str(r.get("model")) for r in found]
                  else "different_model_on_cat_port", found)


def delete_profile(cfg, profile_id) -> None:
    """Loescht ein Profil (nie das aktive oder das Rueckfall-Profil)."""
    data = _load(cfg)
    if data is None:
        raise ValueError("no radio profiles")
    if profile_id == data.get("active"):
        raise ValueError("cannot delete the active profile")
    trial = data.get("trial")
    if trial and profile_id == trial.get("from"):
        raise ValueError("cannot delete the fallback profile of a running trial")
    before = len(data["profiles"])
    data["profiles"] = [p for p in data["profiles"] if p.get("id") != profile_id]
    if len(data["profiles"]) == before:
        raise ValueError(f"unknown radio profile {profile_id!r}")
    _save(cfg, data)
