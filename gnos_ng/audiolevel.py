"""Lautstaerke-/Pegelregler fuer die aktive Funk-Soundkarte.

Baut auf den Modem-Dateien auf (``direwolf.conf``/``mercury-gnos.ini``), ohne
das laufende Modem anzuhalten.  Linux nutzt ``amixer`` (ALSA), Windows einen
eigenen Endpunkt-Mixer in :mod:`gnos_ng.audiomixer_win`.  Der Empfangspegel
wird passiv aus dem Direwolf-Log gewonnen (``audio level = N(M/L)``); das
Modem wird dafuer nie angefasst.

Nur reine Logik: Hardware-Aufrufe laufen ueber ``subprocess.run`` und koennen
in Tests durch Mocks ersetzt werden.  Es werden nie ``~/.config/gnos-ng/gnos.ini``
oder echte Soundkarten angesprochen.
"""

from __future__ import annotations

import os
import re
import statistics
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

from . import stationsetup

# Schwellen fuer den Empfangspegel (Direwolf "audio level = N(M/L)").
# ~50 ist gut, unter ~20 zu leise, ueber ~100 uebersteuert/clippt.
LEVEL_LOW = 20        # Median darunter -> "low"
LEVEL_HIGH = 80       # Median ab hier -> "high" (bis LEVEL_CLIP)
LEVEL_CLIP = 100      # Median/Max darueber -> "clip"

# Nur die letzten N Zeilen mit Pegel zaehlen (bzw. max. Lesegroesse).
RX_LINE_LIMIT = 200
RX_MAX_BYTES = 262144
# Status, Median und Maximum nur aus den letzten Treffern: nach einer
# Regleraenderung sollen alte Pegel (z. B. Uebersteuerung vor dem Zurueckdrehen)
# die Anzeige nicht lange festhalten.
RX_RECENT = 10

# ALSA-Kartenkennung: nur sichere Zeichen, bevor amixer aufgerufen wird.
_CARD_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,40}$")

# Direwolf-Pegelzeile: AFSK "audio level = 48(25/22)", bei QPSK/8PSK (2400 Bd und
# mehr) ohne Klammer: "audio level = 13   FX.25   0000".
_LEVEL_RE = re.compile(r"audio level\s*=\s*(\d+)(?:\s*\(\s*\d+\s*/\s*\d+\s*\))?")

# Bevorzugte Simple-Control-Namen je Richtung (erster Treffer gewinnt).
_RX_ORDER = ("Mic", "Capture", "Line", "Input", "ADC")
_TX_ORDER = ("Speaker", "PCM", "Master", "Headphone", "Playback")


# ---------------------------------------------------------------------------
# Kennungen aufloesen
# ---------------------------------------------------------------------------
def linux_card(audio: str) -> str:
    """ALSA-Kartenkennung aus einer ``ADEVICE``/``input_device``-Kennung.

    ``plughw:CARD=Device,DEV=0`` -> ``"Device"``, ``hw:1,0``/``plughw:1`` ->
    ``"1"``.  ``default``/leer (oder unerkannt) -> ``""`` (Standardkarte).
    """
    audio = (audio or "").strip()
    if not audio:
        return ""
    m = re.match(
        r"^(?:(?:plughw|hw):)?(?:CARD=([A-Za-z0-9_.-]+)(?:,DEV=\d+)?|(\d+)(?:,\d+)?)$",
        audio, re.IGNORECASE,
    )
    if not m:
        return ""
    return (m.group(1) or m.group(2)) or ""


def windows_paren(audio: str) -> str:
    """Klammerinhalt des Windows-Geraetenamens zu einer Audiokennung.

    Direwolf schreibt ``"<ein> <aus>"``; der Name kommt aus
    ``stationsetup._detect_windows_sound()`` (z. B. "Mikrofon (USB Audio
    Device)").  Steht der Klammerinhalt schon direkt in ``audio``, wird er
    unveraendert uebernommen.  Leer = nicht aufloesbar.
    """
    audio = (audio or "").strip()
    if not audio:
        return ""
    m = re.search(r"\(([^()]*)\)", audio)
    if m:
        return m.group(1).strip()
    try:
        cards = stationsetup._detect_windows_sound()
    except Exception:
        cards = []
    for card in cards or []:
        if card.get("id") == audio:
            name = (card.get("name") or "").strip()
            m = re.search(r"\(([^()]*)\)", name)
            return (m.group(1).strip() if m else name)
    return ""


def _sound_name(audio: str) -> str:
    """Anzeigename der Soundkarte fuer das Label."""
    if os.name == "nt":
        return windows_paren(audio) or audio
    return linux_card(audio) or audio


def _active_profile_name(app) -> str:
    """Name des aktiven Funkgeraet-Profils, sonst leer."""
    try:
        from . import radios
        data = radios._load(app.cfg)
        if data:
            active = radios._find_profile(data, data.get("active"))
            if active:
                return str(active.get("name") or "")
    except Exception:
        pass
    return ""


# ---------------------------------------------------------------------------
# Geraete je aktivem Port
# ---------------------------------------------------------------------------
def active_audio_devices(app) -> list[dict]:
    """Eine Soundkarte je aktivem Funk-Port (Modem ``direwolf``/``mercury``).

    Je Port ein Eintrag ``{"id", "port", "modem", "label", "audio"}``; bei
    Fehlern zusaetzlich ``"error"`` (dann ohne Regler).  Zwei Ports mit
    derselben Karte erscheinen als zwei Eintraege.
    """
    cfg = app.cfg
    try:
        dw_info = stationsetup._parse_direwolf_conf(
            stationsetup.resolve_direwolf_path(cfg))
    except Exception:
        dw_info = {"adevice": ""}
    try:
        mc_info = stationsetup._parse_mercury_ini(
            stationsetup.resolve_mercury_path(cfg))
    except Exception:
        mc_info = {"input_device": ""}

    profile_name = _active_profile_name(app)
    devices: list[dict] = []
    for port in cfg.ports():
        modem = (port.modem or "").strip().lower()
        if modem not in ("direwolf", "mercury"):
            continue
        entry: dict[str, Any] = {
            "id": f"port:{port.name}",
            "port": port.name,
            "modem": modem,
        }
        if modem == "direwolf":
            audio = (dw_info.get("adevice") or "").strip()
        else:
            audio = (mc_info.get("input_device") or "").strip()
        entry["audio"] = audio

        error = ""
        if os.name != "nt" and not linux_card(audio):
            error = "no fixed sound card"
        if error:
            entry["error"] = error

        base = profile_name or port.name
        sound = _sound_name(audio)
        entry["label"] = f"{base} ({sound})" if sound else base
        devices.append(entry)
    return devices


# ---------------------------------------------------------------------------
# Mixer Linux (amixer, ALSA)
# ---------------------------------------------------------------------------
def _valid_card(card: str) -> bool:
    return bool(card) and bool(_CARD_RE.fullmatch(card))


def _run_amixer(card: str, args: list, run):
    """Einen ``amixer -c <card> ...``-Aufruf ausfuehren (kein Shell)."""
    cmd = ["amixer", "-c", card] + list(args)
    try:
        return run(cmd, capture_output=True, text=True, timeout=5,
                   encoding="utf-8", errors="replace",
                   env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return None


def _amixer_controls(card: str, run) -> list:
    """Simple-Control-Namen einer Karte (``scontrols``)."""
    res = _run_amixer(card, ["scontrols"], run)
    if res is None or getattr(res, "returncode", 1) != 0:
        return []
    names = []
    for line in (res.stdout or "").splitlines():
        m = re.search(r"Simple mixer control '([^']+)'", line)
        if m:
            names.append(m.group(1))
    return names


def _parse_sget(text: str) -> dict:
    """Parsed die Ausgabe von ``amixer sget '<name>'``."""
    info: dict[str, Any] = {"capabilities": [], "percent": None,
                            "muted": False, "enabled": None}
    states: list[bool] = []
    for line in (text or "").splitlines():
        low = line.strip().lower()
        if low.startswith("capabilities:"):
            info["capabilities"] = low.split(":", 1)[1].split()
            continue
        m = re.search(r"\[(\d+)%\]", line)
        if m and info["percent"] is None:
            info["percent"] = int(m.group(1))
        for m2 in re.finditer(r"\[(on|off)\]", low):
            states.append(m2.group(1) == "on")
    if states:
        info["enabled"] = states[-1]
        info["muted"] = not states[-1]
    return info


def _amixer_sget(card: str, name: str, run):
    res = _run_amixer(card, ["sget", name], run)
    if res is None or getattr(res, "returncode", 1) != 0:
        return None
    return _parse_sget(res.stdout or "")


def _select_control(card, names, order, cap, run):
    """Erster Control aus ``order`` mit der Faehigkeit ``cap``."""
    for name in order:
        if name not in names:
            continue
        info = _amixer_sget(card, name, run)
        if info is None:
            continue
        if cap in info.get("capabilities", []):
            return name, info
    return None, None


def _control_entry(name: str, info: dict) -> dict:
    return {"available": True, "percent": int(info.get("percent") or 0),
            "muted": bool(info.get("muted")), "name": name}


def _empty_controls() -> dict:
    return {
        "rx": {"available": False, "percent": 0, "muted": False, "name": ""},
        "tx": {"available": False, "percent": 0, "muted": False, "name": ""},
        "agc": {"available": False, "enabled": False},
    }


def mixer_read(card: str, run=subprocess.run) -> dict:
    """RX/TX/AGC-Regler einer ALSA-Karte lesen (nur lesend, nichts setzen)."""
    result = _empty_controls()
    if not _valid_card(card):
        return result
    names = _amixer_controls(card, run)
    if not names:
        return result
    name, info = _select_control(card, names, _RX_ORDER, "cvolume", run)
    if name is not None:
        result["rx"] = _control_entry(name, info)
    name, info = _select_control(card, names, _TX_ORDER, "pvolume", run)
    if name is not None:
        result["tx"] = _control_entry(name, info)
    if "Auto Gain Control" in names:
        info = _amixer_sget(card, "Auto Gain Control", run)
        if info is not None:
            result["agc"] = {"available": True, "enabled": bool(info["enabled"])}
    return result


def mixer_set(card: str, which: str, percent: int, run=subprocess.run) -> dict:
    """RX (capture) oder TX (playback) auf ``percent`` setzen."""
    if not _valid_card(card):
        return {"ok": False, "error": "invalid sound card"}
    if which not in ("rx", "tx"):
        return {"ok": False, "error": "invalid channel"}
    names = _amixer_controls(card, run)
    if which == "rx":
        name, _ = _select_control(card, names, _RX_ORDER, "cvolume", run)
        direction = "capture"
    else:
        name, _ = _select_control(card, names, _TX_ORDER, "pvolume", run)
        direction = "playback"
    if name is None:
        return {"ok": False, "error": "no volume control"}
    res = _run_amixer(card, ["sset", name, f"{percent}%", direction], run)
    if res is None or getattr(res, "returncode", 1) != 0:
        return {"ok": False, "error": "mixer write failed"}
    return {"ok": True, "percent": int(percent)}


def mixer_set_agc(card: str, enabled: bool, run=subprocess.run) -> dict:
    """``Auto Gain Control`` ein-/ausschalten (nur Linux)."""
    if not _valid_card(card):
        return {"ok": False, "error": "invalid sound card"}
    res = _run_amixer(card, ["sset", "Auto Gain Control",
                             "on" if enabled else "off"], run)
    if res is None or getattr(res, "returncode", 1) != 0:
        return {"ok": False, "error": "AGC not available"}
    return {"ok": True, "enabled": bool(enabled)}


# ---------------------------------------------------------------------------
# Empfangspegel aus dem Direwolf-Log
# ---------------------------------------------------------------------------
def _median(values: list) -> int:
    if not values:
        return 0
    return int(statistics.median(values))


def _level_status(median: int, maximum: int) -> str:
    if maximum > LEVEL_CLIP or median > LEVEL_CLIP:
        return "clip"
    if median < LEVEL_LOW:
        return "low"
    if median < LEVEL_HIGH:
        return "ok"
    return "high"


def rx_levels(path, max_bytes: int = RX_MAX_BYTES, now=None,
              min_offset: int = 0) -> dict:
    """Empfangspegel aus dem Direwolf-Log der letzten ~256 KB.

    ``age_s`` ist der Zeitabstand der letzten Dateiaenderung (Direwolf-Zeilen
    tragen keinen Zeitstempel).  ``count`` zaehlt die Pegeltreffer in den
    letzten ``RX_LINE_LIMIT`` Zeilen.  Median, Maximum und Status gelten nur
    fuer die letzten ``RX_RECENT`` Treffer.  ``min_offset``: Dateigroesse beim
    letzten Regler-Eingriff - aeltere Zeilen zaehlen nicht mehr (ist die Datei
    kleiner geworden, wird der Wert ignoriert).
    """
    result: dict[str, Any] = {"available": False, "count": 0, "last": 0,
                              "median": 0, "max": 0, "status": "none",
                              "age_s": None}
    if now is None:
        now = time.time()
    path = Path(path)
    try:
        stat = path.stat()
    except OSError:
        return result
    try:
        with open(path, "rb") as fh:
            start = 0
            if stat.st_size > max_bytes:
                start = stat.st_size - max_bytes
            if 0 < min_offset <= stat.st_size:
                start = max(start, min_offset)
            fh.seek(start)
            data = fh.read(max_bytes)
    except OSError:
        return result
    lines = data.decode("utf-8", "replace").splitlines()
    hits = []
    for line in lines[-RX_LINE_LIMIT:]:
        m = _LEVEL_RE.search(line)
        if m:
            hits.append(int(m.group(1)))
    if not hits:
        return result
    result["available"] = True
    result["count"] = len(hits)
    result["last"] = hits[-1]
    recent = hits[-RX_RECENT:]
    result["median"] = _median(recent)
    result["max"] = max(recent)
    result["status"] = _level_status(result["median"], result["max"])
    result["age_s"] = int(now - stat.st_mtime)
    return result
