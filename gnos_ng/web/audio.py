"""Web-Schicht fuer die Lautstaerke-/Pegelregler der aktiven Soundkarte.

Duenn und ohne Zugriff auf ``gnos_ng/web/static/*`` oder ``server.py``: nur
``get_audio``, ``set_volume`` und ``set_agc``.  Der Server (Anmeldung, CSRF,
Routen) wird ausserhalb verdrahtet.
"""

from __future__ import annotations

import os
from typing import Any

from .. import audiolevel
from .. import audiomixer_win
from .. import txtest


def _empty_controls() -> dict:
    return {
        "rx": {"available": False, "percent": 0, "muted": False, "name": ""},
        "tx": {"available": False, "percent": 0, "muted": False, "name": ""},
        "agc": {"available": False, "enabled": False},
    }


def _controls(app, device: dict) -> dict:
    audio = device.get("audio", "")
    if os.name == "nt":
        paren = audiolevel.windows_paren(audio)
        if not paren:
            return _empty_controls()
        info = audiomixer_win.win_get(paren)
        info["agc"] = {"available": False, "enabled": False}
        return info
    card = audiolevel.linux_card(audio)
    if not card:
        return _empty_controls()
    return audiolevel.mixer_read(card)


def _level(app, device: dict) -> dict:
    if device.get("modem") == "mercury":
        return {"available": False, "status": "none",
                "note": "no level source for Mercury"}
    try:
        log_dir = app.cfg.log_path.parent
    except Exception:
        return {"available": False, "status": "none"}
    path = log_dir / f"{device['port']}-modem-autostart.log"
    marks = getattr(app, "_audio_level_mark", None) or {}
    res = audiolevel.rx_levels(path, min_offset=marks.get(device.get("id"), 0))
    # Direwolf hat eine Pegelquelle, auch wenn noch kein Paket empfangen wurde
    if not res.get("available"):
        res = dict(res, available=True)
    return res


def _mark_level(app, device: dict) -> None:
    """Nach einer Regleraenderung zaehlen nur noch neue Pegelzeilen."""
    try:
        path = app.cfg.log_path.parent / f"{device['port']}-modem-autostart.log"
        size = path.stat().st_size
    except Exception:
        return
    marks = getattr(app, "_audio_level_mark", None)
    if marks is None:
        marks = app._audio_level_mark = {}
    marks[device.get("id")] = size


def get_audio(app) -> dict:
    """Zustand aller aktiven Funk-Soundkarten (Regler + Empfangspegel)."""
    platform = "windows" if os.name == "nt" else "linux"
    devices = []
    for dev in audiolevel.active_audio_devices(app):
        entry = dict(dev)
        if dev.get("error"):
            entry["controls"] = _empty_controls()
            entry["level"] = {"available": False, "status": "none"}
        else:
            entry["controls"] = _controls(app, dev)
            entry["level"] = _level(app, dev)
        entry["txtest"] = txtest.available(app, dev.get("id"))
        devices.append(entry)
    return {"platform": platform, "devices": devices}


def _find_device(app, device_id: str):
    for dev in audiolevel.active_audio_devices(app):
        if dev.get("id") == device_id:
            return dev
    return None


def _validate_volume_body(body) -> tuple:
    """(device_id, which, percent) oder (None, None, error)."""
    if not isinstance(body, dict):
        return None, None, None, "invalid request"
    device_id = body.get("id")
    which = body.get("which")
    percent = body.get("percent")
    if not isinstance(device_id, str) or not device_id:
        return None, None, None, "invalid id"
    if which not in ("rx", "tx"):
        return None, None, None, "invalid channel"
    if type(percent) is not int or not (0 <= percent <= 100):
        return None, None, None, "invalid percent"
    return device_id, which, percent, None


def set_volume(app, body: dict) -> tuple[int, dict]:
    """RX/TX-Lautstaerke eines Ports setzen (Geraetezustand, keine Konfig)."""
    device_id, which, percent, err = _validate_volume_body(body)
    if err:
        return 400, {"ok": False, "error": err}
    device = _find_device(app, device_id)
    if device is None:
        return 400, {"ok": False, "error": "unknown device"}
    if device.get("error"):
        return 400, {"ok": False, "error": device["error"]}
    audio = device.get("audio", "")
    if os.name == "nt":
        paren = audiolevel.windows_paren(audio)
        if not paren:
            return 400, {"ok": False, "error": "no fixed sound card"}
        res = audiomixer_win.win_set(paren, which, percent)
    else:
        card = audiolevel.linux_card(audio)
        if not card:
            return 400, {"ok": False, "error": "no fixed sound card"}
        res = audiolevel.mixer_set(card, which, percent)
    if not res.get("ok"):
        return 400, {"ok": False, "error": res.get("error", "mixer write failed")}
    if which == "rx":
        _mark_level(app, device)
    return 200, {"ok": True, "percent": percent}


def set_agc(app, body: dict) -> tuple[int, dict]:
    """Auto Gain Control ein-/ausschalten (nur Linux)."""
    if os.name == "nt":
        return 400, {"ok": False, "error": "AGC is not available on Windows"}
    if not isinstance(body, dict):
        return 400, {"ok": False, "error": "invalid request"}
    device_id = body.get("id")
    enabled = body.get("enabled")
    if not isinstance(device_id, str) or not device_id:
        return 400, {"ok": False, "error": "invalid id"}
    if type(enabled) is not bool:
        return 400, {"ok": False, "error": "invalid enabled"}
    device = _find_device(app, device_id)
    if device is None:
        return 400, {"ok": False, "error": "unknown device"}
    if device.get("error"):
        return 400, {"ok": False, "error": device["error"]}
    card = audiolevel.linux_card(device.get("audio", ""))
    if not card:
        return 400, {"ok": False, "error": "no fixed sound card"}
    res = audiolevel.mixer_set_agc(card, enabled)
    if not res.get("ok"):
        return 400, {"ok": False, "error": res.get("error", "AGC not available")}
    _mark_level(app, device)
    return 200, {"ok": True, "enabled": enabled}


def txtest_start(app, body: dict) -> tuple[int, dict]:
    """Sendepegel-Test starten (PTT + 1-kHz-Ton ueber die Funk-Soundkarte)."""
    if not isinstance(body, dict):
        return 400, {"ok": False, "error": "invalid request"}
    device_id = body.get("device")
    if not isinstance(device_id, str) or not device_id:
        return 400, {"ok": False, "error": "invalid device"}
    if _find_device(app, device_id) is None:
        return 400, {"ok": False, "error": "unknown device"}
    return txtest.start(app, device_id, body.get("seconds"))


def txtest_stop(app) -> tuple[int, dict]:
    """Laufenden Sendepegel-Test abbrechen (PTT geht sofort aus)."""
    return txtest.stop(app)


def txtest_status(app) -> tuple[int, dict]:
    """Zustand des Sendepegel-Tests."""
    return 200, txtest.status()
