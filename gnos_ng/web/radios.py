"""Web-Schnittstelle fuer "Meine Funkgeraete" (Profile, Erkennung, Wechsel).

Gleicher Schutz wie ``/api/setup``: Anmeldung und CSRF prueft der Server,
hier wird nur der Inhalt gebaut.  Scan/Test/Wechsel laufen unter einem
gemeinsamen Lock und werden abgelehnt, solange gnos sendet; ein Wechsel
braucht zusaetzlich eine ruhige Verbindung (``force`` erlaubt, sie zu
trennen, nie aber mitten in der Aussendung).
"""

from __future__ import annotations

import dataclasses
import os
import logging
import threading
import time
from typing import Any, Optional

from .. import radios, stationsetup as core
from .. import hwdetect, radiodetect, rigctld_recovery
from . import stationsetup as websetup

_LOCK = threading.Lock()
_log = logging.getLogger(__name__)


def _profile_entry(app, profile: dict, is_active: bool) -> dict[str, Any]:
    """Profil ohne Dateiinhalte (nur Metadaten fuer die Oberflaeche)."""
    model = (profile.get("model") or "")
    m = core._model_by_id(model)
    device = profile.get("device") or {}
    ident = profile.get("ident") or {}
    return {
        "id": profile.get("id"),
        "name": profile.get("name", ""),
        "model": model,
        "model_name": m["name"] if m else (profile.get("name", "") or model),
        "ident": {
            "name": ident.get("name", ""),
            "model": ident.get("model", ""),
            "civ_addr": ident.get("civ_addr", ""),
        },
        "device": {
            "cat_port": device.get("cat_port", ""),
            "ptt_port": device.get("ptt_port", ""),
            "ptt_method": device.get("ptt_method", ""),
            "ptt_hid": device.get("ptt_hid", ""),
            "ptt_gpio": device.get("ptt_gpio", ""),
            "audio": device.get("audio", ""),
        },
        "band": _band_of(profile),
        "active": is_active,
    }


def _band_of(profile: dict) -> str:
    ports = (profile.get("ini") or {}).get("ports") or {}
    if not ports.get("active"):
        return ""                      # Profil ohne Funkgeraet
    default = (ports.get("default") or "").strip()
    if default:
        return default
    active = ports.get("active") or []
    return active[0] if active else ""


def _cat_port_present(device: str) -> bool:
    """Billige Praesenzpruefung: Pfad existiert bzw. COM-Liste (kein Proben)."""
    device = (device or "").strip()
    if not device:
        return False
    if os.name == "nt":
        try:
            ports = {p.get("device", "").upper()
                     for p in core._detect_windows_serial()}
        except Exception:
            return False
        return device.upper() in ports
    return os.path.exists(device)


def _hint(app, data: dict) -> Optional[dict]:
    """Hinweis, wenn der CAT-Port des aktiven Profils fehlt, ein anderer aber da ist.

    gnos schaltet nie selbst um; es meldet nur, welches Profil stattdessen
    angeschlossen zu sein scheint."""
    active_id = data.get("active")
    active = radios._find_profile(data, active_id)
    if active is None:
        return None
    active_cat = (active.get("device") or {}).get("cat_port", "")
    if radios.network_cat_address(active_cat):
        return None
    if _cat_port_present(active_cat):
        return None
    for p in data.get("profiles", []):
        if p.get("id") == active_id:
            continue
        cat = (p.get("device") or {}).get("cat_port", "")
        if cat and _cat_port_present(cat):
            return {"profile_id": p.get("id"), "name": p.get("name", "")}
    return None


def _trial_info(app, data: dict) -> Optional[dict]:
    trial = data.get("trial")
    if not trial:
        return None
    to_profile = radios._find_profile(data, trial.get("to"))
    deadline = trial.get("deadline")
    remaining = (max(0.0, float(deadline) - time.time())
                 if deadline is not None else radios.TRIAL_SECONDS)
    return {
        "from": trial.get("from"),
        "to": trial.get("to"),
        "name": (to_profile or {}).get("name", ""),
        "deadline": deadline,
        "remaining": remaining,
    }


def trial_summary(app) -> Optional[dict]:
    """Kurzfassung fuer /api/status (Balken auf jeder Seite)."""
    try:
        data = radios._load(app.cfg)
    except Exception:
        return None
    if not data:
        return None
    info = _trial_info(app, data)
    if info is None:
        return None
    # Nur statische Felder: der Countdown laeuft im Browser, sonst wuerde
    # /api/status jede Sekunde ein neues Ereignis ausloesen.
    return {"from": info["from"], "to": info["to"], "name": info["name"],
            "deadline": info["deadline"]}


def _enumeration() -> tuple[list, list]:
    """Serielle Schnittstellen und Soundkarten (nur lesend, kein Proben)."""
    try:
        serial = [{"device": p.get("device"), "label": p.get("label")}
                  for p in radiodetect._enumerate_serial()]
    except Exception:
        serial = []
    try:
        sounds = [{"id": s.get("id"), "name": s.get("name"),
                   "label": s.get("label")}
                  for s in radiodetect._enumerate_sound()]
    except Exception:
        sounds = []
    return serial, sounds


def get_radios(app) -> dict[str, Any]:
    """GET /api/radios: Profile, Probebetrieb, Hinweis (nie Dateiinhalte)."""
    data = radios._load(app.cfg)
    if data is None:
        data = {"version": radios._VERSION, "active": None, "previous": None,
                "profiles": [], "trial": None}
    active_id = data.get("active")
    profiles = [_profile_entry(app, p, p.get("id") == active_id)
                for p in data.get("profiles", [])]
    serial, sounds = _enumeration()
    try:
        hid = [dataclasses.asdict(h) for h in hwdetect.hid_devices()]
    except Exception:
        hid = []
    try:
        interfaces = hwdetect.cm108_interfaces()
    except Exception:
        interfaces = []
    return {
        "ok": True,
        "profiles": profiles,
        "active": active_id,
        "previous": (data.get("previous")
                     if radios._find_profile(data, data.get("previous"))
                     else None),
        "trial": _trial_info(app, data),
        "hint": _hint(app, data),
        "models": core.RADIO_MODELS,
        "serial_ports": serial,
        "sound_cards": sounds,
        "hid_devices": hid,
        "interfaces": interfaces,
    }


def _tx_blocked(app) -> Optional[dict]:
    blockers = websetup._restart_blockers(app, force=True)
    if blockers:
        return {"ok": False, "blocked": True, "can_force": False,
                "blockers": blockers}
    return None


def scan_radios(app) -> tuple[int, dict]:
    with _LOCK:
        _log.info("radio web: manual scan requested")
        blocked = _tx_blocked(app)
        if blocked:
            _log.info("radio web: manual scan blocked: %r", blocked)
            return 409, blocked
        try:
            res = radiodetect.scan()
            blockers = websetup._restart_blockers(app, force=False)
            recovery = rigctld_recovery.recover_stale_rigctlds(app, blockers)
            _log.info("radio web: scan_id=%s recovery=%r blockers=%r",
                      res.get("scan_id", "?"), recovery, blockers)
            if recovery["restarted"]:
                _log.info("radio web: scan_id=%s rigctld restart completed; repeating read-only scan",
                          res.get("scan_id", "?"))
                res = radiodetect.scan()
            res["warnings"] = list(res.get("warnings") or []) + recovery["warnings"]
            res["recovery"] = recovery
        except Exception as exc:
            _log.exception("radio web: manual scan failed")
            return 500, {"ok": False, "error": str(exc)}
        for hit in res.get("radios", []):
            hit["hints"] = radiodetect.model_hints(hit.get("model", ""),
                                                  hit.get("cat_baud", ""))
        res["models"] = core.RADIO_MODELS
        res["ok"] = True
        return 200, res


def _hold_modems(app) -> list:
    """Laufende Modem-Ports anhalten, damit die Sendeleitung frei wird.

    Direwolf/Mercury halten den seriellen Sende-Port des aktiven Geraets
    offen; ohne Freigabe laesst er sich fuer den Test nicht oeffnen."""
    held = []
    for port in list(app.ports.values()):
        if (getattr(port, "running", False)
                and port.cfg.modem in ("direwolf", "mercury", "auto", "ax25")):
            try:
                with app.port_context(port):
                    port.stop()
                held.append(port)
            except Exception:
                app.log.exception("radio test: could not stop port %s", port.name)
    if held:
        time.sleep(1.0)
    return held


def _release_modems(app, held: list) -> None:
    for port in held:
        try:
            with app.port_context(port):
                if port.cfg.modem == "mercury":
                    app._autostart_mercury()
                port.start()
        except Exception:
            app.log.exception("radio test: could not restart port %s", port.name)


def test_radio(app, body: dict) -> tuple[int, dict]:
    with _LOCK:
        details = {key: body.get(key) for key in (
            "kind", "cat_port", "cat_baud", "civ_addr", "ptt_port", "ptt_line",
            "ptt_method", "ptt_hid", "ptt_gpio", "audio")}
        _log.info("radio web: device test requested settings=%r", details)

        def run_test(kind):
            started = time.monotonic()
            result = _test_radio_inner(app, body, kind)
            _log.info("radio web: device test kind=%r elapsed=%.3fs result=%r",
                      kind, time.monotonic() - started, result)
            return result

        blocked = _tx_blocked(app)
        if blocked:
            _log.info("radio web: device test blocked: %r", blocked)
            return 409, blocked
        kind = str(body.get("kind", ""))
        if kind == "ptt":
            # Sendetest: nie bei laufender Verbindung, Modem kurz anhalten
            busy = websetup._restart_blockers(app, False)
            if busy:
                _log.info("radio web: PTT test blocked by connections: %r", busy)
                return 409, {"ok": False, "blocked": True, "can_force": False,
                             "blockers": busy}
            held = _hold_modems(app)
            try:
                return run_test(kind)
            finally:
                _release_modems(app, held)
        return run_test(kind)


def _test_radio_inner(app, body: dict, kind: str) -> tuple[int, dict]:
    if True:
        try:
            if kind == "cat":
                hit = {"cat_port": str(body.get("cat_port", "")),
                       "cat_baud": str(body.get("cat_baud", "")),
                       "civ_addr": str(body.get("civ_addr", ""))}
                return 200, {"ok": True, **radiodetect.test_cat(hit)}
            if kind == "audio":
                return 200, {"ok": True,
                             **radiodetect.test_audio(str(body.get("audio", "")))}
            if kind == "ptt":
                if str(body.get("ptt_method", "")) == "cm108":
                    hid = str(body.get("ptt_hid", ""))
                    gpio = str(body.get("ptt_gpio", "3") or "3")
                    res = radiodetect.test_ptt_cm108(hid, gpio)
                    return 200, {"ok": True, **res}
                cat_port = str(body.get("cat_port", ""))
                baud = int(body.get("cat_baud") or 0)
                civ = str(body.get("civ_addr", ""))
                ptt_port = str(body.get("ptt_port", ""))
                line = str(body.get("ptt_line", "RTS") or "RTS").upper()
                if ptt_port:
                    res = radiodetect.test_ptt(cat_port, baud, civ, ptt_port, line)
                else:
                    hit = {"cat_port": cat_port, "cat_baud": baud,
                           "civ_addr": civ,
                           "ptt_candidates": body.get("ptt_candidates") or []}
                    found = radiodetect.find_ptt(hit)
                    res = {"keyed": found is not None,
                           **({"ptt_port": found["ptt_port"],
                               "ptt_line": found["ptt_line"]} if found else {})}
                return 200, {"ok": True, **res}
        except (ValueError, TypeError) as exc:
            return 400, {"ok": False, "error": str(exc)}
        return 400, {"ok": False, "error": "kind"}


TX_WAIT = 20.0     # Sekunden, die auf das Ende einer Aussendung gewartet wird


def _switch_blockers(app, force: bool) -> Optional[dict]:
    """Beim Profilwechsel immer hart (Verbindungen werden getrennt).

    Nur eine laufende Aussendung wird nie abgebrochen: kurz abwarten (bis
    20 s), sonst melden."""
    if force:
        return None
    deadline = time.time() + TX_WAIT
    blockers = websetup._restart_blockers(app, True)
    while blockers and time.time() < deadline:
        time.sleep(0.5)
        blockers = websetup._restart_blockers(app, True)
    if blockers:
        # Nur noch die Aussendung haelt auf; der Benutzer darf erzwingen
        return {"ok": False, "blocked": True, "can_force": True,
                "blockers": blockers}
    return None


def _missing_device(app, target: Optional[dict]) -> Optional[dict]:
    """Vorab-Pruefung: Zielgeraet fehlt -> ``{name, found}``, sonst ``None``.

    ``ident`` unbekannt oder Ports belegt ("in use") -> ``None`` (nicht
    blockieren).  Wird nur aufgerufen, wenn gerade nicht gesendet wird.
    """
    if not target:
        return None
    ident = target.get("ident") or {}
    model = str(ident.get("model") or "").strip()
    device = target.get("device") or {}
    cat = device.get("cat_port", "")
    if device.get("ptt_method") == "cm108":
        hid = device.get("ptt_hid", "")
        if not hid or not radios.cat_port_present(hid):
            _log.warning("radio web: preflight CM108 PTT device missing "
                         "profile=%r hid=%r", target.get("id"), hid)
            return {"name": target.get("name") or ident.get("name") or model,
                    "found": []}
        return None
    if not model:
        return None
    network = radios.network_cat_address(cat)
    if network and (target.get("device") or {}).get("shared"):
        from .. import cat as cat_module
        try:
            cat_module.RigctldClient(*network, timeout=2).frequency()
            return None
        except (cat_module.CatError, ValueError, OSError) as exc:
            _log.warning("radio web: shared CAT unavailable profile=%r endpoint=%r: %s",
                         target.get("id"), cat, exc)
            return {"name": ident.get("name") or model, "found": []}
    if network or model in ("1", "2"):
        _log.info("radio web: preflight profile=%r uses network/virtual CAT; no serial identity scan",
                  target.get("id"))
        return None
    if not cat:
        _log.info("radio web: preflight profile=%r no CAT port configured", target.get("id"))
        return None
    _log.info("radio web: preflight profile=%r expected_model=%s CAT=%r",
              target.get("id"), model, cat)
    try:
        res = radiodetect.scan(devices=[cat])
    except Exception:
        _log.exception("radio web: preflight scan failed profile=%r CAT=%r", target.get("id"), cat)
        return None
    if any("in use" in str(w) for w in (res.get("warnings") or [])):
        _log.info("radio web: preflight CAT busy profile=%r warnings=%r",
                  target.get("id"), res.get("warnings"))
        return None
    found_models = [str(r.get("model") or "") for r in res.get("radios", [])]
    if model in found_models:
        _log.info("radio web: preflight matched profile=%r models=%r", target.get("id"), found_models)
        return None
    if not found_models and radios.cat_port_present(cat):
        _log.info("radio web: preflight unknown profile=%r CAT=%r present without response",
                  target.get("id"), cat)
        return None
    found = [r.get("name", "") for r in res.get("radios", [])]
    _log.warning("radio web: preflight mismatch profile=%r CAT=%r expected=%s found=%r",
                 target.get("id"), cat, model, found_models)
    return {"name": ident.get("name") or model, "found": found}


def activate_radio(app, body: dict, force: bool = False) -> tuple[int, dict]:
    with _LOCK:
        _log.info("radio web: activate requested target=%r force=%s accept_missing=%s",
                  body.get("profile_id"), force, bool(body.get("accept_missing")))
        blocked = _switch_blockers(app, force)
        if blocked:
            _log.info("radio web: activate blocked: %r", blocked)
            return 409, blocked
        target_id = str(body.get("profile_id", ""))
        if not body.get("accept_missing"):
            data = radios._load(app.cfg)
            target = radios._find_profile(data, target_id) if data else None
            missing = _missing_device(app, target)
            if missing:
                return 409, {"ok": False, "missing": missing}
        try:
            radios.activate(app.cfg, target_id)
        except ValueError as exc:
            _log.warning("radio web: activate rejected target=%r: %s", target_id, exc)
            return 400, {"ok": False, "error": str(exc)}
        code, res = websetup.request_restart(app, force=True, ignore_tx=force)
        _log.info("radio web: activate restart target=%r status=%s result=%r", target_id, code, res)
        if code == 200:
            res["ok"] = True
        return code, res


def revert_radio(app, force: bool = False,
                 accept_missing: bool = False) -> tuple[int, dict]:
    with _LOCK:
        _log.info("radio web: revert requested force=%s accept_missing=%s", force, accept_missing)
        blocked = _switch_blockers(app, force)
        if blocked:
            _log.info("radio web: revert blocked: %r", blocked)
            return 409, blocked
        if not accept_missing:
            missing = _missing_device(app, radios.revert_target(app.cfg))
            if missing:
                return 409, {"ok": False, "missing": missing}
        try:
            done = radios.revert(app.cfg)
        except ValueError as exc:
            _log.warning("radio web: revert rejected: %s", exc)
            return 400, {"ok": False, "error": str(exc)}
        if not done:
            return 400, {"ok": False, "error": "nothing to revert"}
        code, res = websetup.request_restart(app, force=True, ignore_tx=force)
        _log.info("radio web: revert restart status=%s result=%r", code, res)
        if code == 200:
            res["ok"] = True
        return code, res


def confirm_radio(app) -> dict:
    with _LOCK:
        return {"ok": radios.confirm(app.cfg)}


def add_radio(app, body: dict) -> dict:
    with _LOCK:
        name = str(body.get("name", "") or "").strip()
        setup = {
            "model": str(body.get("model", "") or "").strip(),
            "cat_port": str(body.get("cat_port", "") or "").strip(),
            "cat_baud": str(body.get("cat_baud", "19200") or "19200").strip(),
            "civ_addr": str(body.get("civ_addr", "") or "").strip(),
            "ptt_port": str(body.get("ptt_port", "") or "").strip(),
            "ptt_line": str(body.get("ptt_line", "RTS") or "RTS").strip(),
            "ptt_method": str(body.get("ptt_method", "") or "").strip(),
            "ptt_hid": str(body.get("ptt_hid", "") or "").strip(),
            "ptt_gpio": str(body.get("ptt_gpio", "3") or "3").strip(),
            "ptt_hid_usb_path": str(body.get("ptt_hid_usb_path", "") or "").strip(),
            "audio": str(body.get("audio", "") or "").strip(),
            "audio_name": str(body.get("audio_name", "") or "").strip(),
            "band": str(body.get("band", "vhf") or "vhf").strip(),
            "ax25_baud": str(body.get("ax25_baud", "2400") or "2400").strip(),
        }
        try:
            profile = radios.add_profile(app.cfg, name, setup)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True,
                "profile": _profile_entry(app, profile, is_active=False)}


def rename_radio(app, body: dict) -> dict:
    with _LOCK:
        profile_id = str(body.get("profile_id", ""))
        name = str(body.get("name", "") or "").strip()
        try:
            name = radios._check_profile_text(name, "name")
            radios.rename_profile(app.cfg, profile_id, name)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True}


def set_ident_radio(app, body: dict) -> dict:
    with _LOCK:
        try:
            radios.set_ident(app.cfg, str(body.get("profile_id", "")),
                             str(body.get("name", "") or ""),
                             str(body.get("model", "") or ""),
                             str(body.get("civ_addr", "") or ""))
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True}


def delete_radio(app, body: dict) -> dict:
    with _LOCK:
        try:
            radios.delete_profile(app.cfg, str(body.get("profile_id", "")))
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True}
