"""Web-Schnittstelle fuer 'Station einrichten'."""

from __future__ import annotations

import os
import signal
import threading
import time
from typing import Any

from .. import stationsetup as core
from . import state as webstate

_LOCK = threading.Lock()
_TX_QUIET = 5.0
_QUIT_INCOMPLETE = 76  # Der Windows-Starter beendet sich ohne Fehlerdialog.


def get_setup(app) -> dict[str, Any]:
    """Liefert aktuellen Zustand, erkannte Hardware und Modellliste (ohne Schluessel)."""
    return {
        "ok": True,
        "state": core.read_state(app.cfg),
        "detected": core.detect(),
        "models": core.RADIO_MODELS,
        "can_restart": os.name != "nt",
    }


def preview_setup(app, body: dict[str, Any]) -> dict[str, Any]:
    """Prueft Eingaben und liefert den Aenderungsplan ohne zu schreiben."""
    with _LOCK:
        det = core.detect()
        res = core.plan(app.cfg, body, det)
        return {
            "ok": bool(res.get("ok")),
            "errors": res.get("errors") or [],
            "changes": res.get("changes") or [],
            "hints": res.get("hints") or [],
            "restart_required": bool(res.get("restart_required")),
        }


def check_hamnet(app, body: dict[str, Any]) -> dict[str, Any]:
    """Prueft DNS, Route, HAMNET-Dienst und optional die Schluesselanmeldung."""
    wanted = body.get("hamnet") if isinstance(body, dict) else None
    wanted = wanted if isinstance(wanted, dict) else {}
    state = core.read_state(app.cfg)
    host = str(wanted.get("host") or state["hamnet"]["host"]).strip()
    try:
        port = int(wanted.get("port") or state["hamnet"]["port"] or 8093)
    except (TypeError, ValueError):
        return {"ok": False, "error": "Invalid HAMNET TCP port."}
    secret = str(wanted.get("secret") or "").strip()
    if not secret:
        secret = (app.cfg.get("port:hamnet", "secret", "") or "").strip()
    # Schluessel sind optional (Standard offener Server); nur wenn einer
    # angegeben ist, prueft hamnet.check die Schluesselanmeldung mit.
    callsign = str(body.get("callsign") or state["callsign"]).strip().upper()
    try:
        ssid = int(body.get("ssid", state["ssid"]))
    except (TypeError, ValueError):
        ssid = state["ssid"]
    if ssid:
        callsign = f"{callsign}-{ssid}"
    from .. import hamnet
    results = hamnet.check(host, port, timeout=3.0, call=callsign, secret=secret)
    login_result = results[-1] if results and results[-1][1].startswith(("login of ", "no answer to the login")) else None
    key_valid = None
    if login_result and ("accepted" in login_result[1] or "refused" in login_result[1]):
        key_valid = login_result[0] == "ok"
    return {
        "ok": True,
        "reachable": bool(results and all(level == "ok" for level, _ in results)),
        "key_valid": key_valid,
        "results": [{"level": level, "text": message} for level, message in results],
    }


def apply_setup(app, body: dict[str, Any]) -> dict[str, Any]:
    """Prueft, sichert und schreibt die Aenderungen atomar."""
    with _LOCK:
        det = core.detect()
        plan_res = core.plan(app.cfg, body, det)
        if not plan_res.get("ok"):
            return plan_res
        return core.apply(app.cfg, plan_res)


def _restart_blockers(app, force: bool) -> list[dict[str, str]]:
    from ..txguard import tx_blockers
    out = tx_blockers(app, _TX_QUIET)
    if force:
        return out
    for port in list(getattr(app, "ports", {}).values()):
        for slot in list(getattr(port, "slots", None) or [port]):
            link = getattr(slot, "link", None)
            if link is not None and getattr(link, "connected", False):
                peer = getattr(link, "peer", None)
                out.append({
                    "kind": "link",
                    "detail": f"{port.name}: {peer}" if peer else str(port.name),
                })
            session = getattr(slot, "session", None)
            if session is not None and (
                getattr(session, "file_sender", None)
                or getattr(session, "smtp_client", None)
            ):
                kind = "transfer" if getattr(session, "file_sender", None) else "mail"
                out.append({"kind": kind, "detail": str(port.name)})
    return out


def _trigger_restart_async(app) -> None:
    """Beendet app sauber, nachdem die HTTP-Antwort gesendet wurde."""
    time.sleep(0.4)
    # Angemeldete Browser sollen nach dem Neustart angemeldet bleiben
    try:
        app._web_save_sessions(app._web_restart_sessions_path())
    except Exception:
        if getattr(app, "log", None) is not None:
            app.log.exception("web: saving sessions before restart failed")
    app.restart_requested = True
    app.running = False
    if (
        os.name != "nt"
        and getattr(app, "_ui_kind", "") == "headless"
        and threading.current_thread() is not threading.main_thread()
    ):
        time.sleep(2.0)
        if not getattr(app, "_setup_exiting", False):
            try:
                os.kill(os.getpid(), signal.SIGINT)
            except OSError:
                pass


def _quit_worker(app) -> None:
    """Raeumt lokal auf und begrenzt auch einen blockierten Shutdown."""
    deadline = threading.Timer(15.0, os._exit, args=(_QUIT_INCOMPLETE,))
    deadline.daemon = True
    deadline.start()
    try:
        app.stop(immediate=True)
    except Exception:
        app._shutdown_incomplete = True
        app.log.exception("web quit: shutdown failed")
    finally:
        code = _QUIT_INCOMPLETE if getattr(app, "_shutdown_incomplete", False) else 0
        # Terminaleingabe oder ein Nicht-Daemon-Thread kann noch blockieren.
        fallback = threading.Timer(2.0, os._exit, args=(code,))
        fallback.daemon = True
        fallback.start()
        deadline.cancel()
        app.web_quit_exit_status = code
        app.web_quit_done.set()


def request_quit(app) -> tuple[int, dict[str, Any]]:
    """Akzeptiert das Bestaetigen des sofortigen Stopps im Browser."""
    if webstate.quit_blocked_by_service():
        return 409, {"ok": False, "service": True}
    return 200, {"ok": True, "quitting": True}


def start_quit(app) -> None:
    """Startet den Stopp nach dem Schreiben der HTTP-Antwort."""
    if app.begin_web_quit():
        threading.Thread(target=_quit_worker, args=(app,),
                         name="gnos-web-quit", daemon=True).start()


def request_restart(app, force: bool = False,
                    ignore_tx: bool = False) -> tuple[int, dict[str, Any]]:
    """Startet gnos sicher neu oder meldet aktive Verbindungen/Aussendungen.

    ``ignore_tx`` nur, wenn der Benutzer den Wechsel ausdruecklich erzwingt
    (Knopf "Trotzdem wechseln"): dann wird auch eine laufende Aussendung
    nicht mehr abgewartet."""
    from ..txguard import seal_for_stop
    def get_blockers():
        return [b for b in _restart_blockers(app, bool(force))
                if not (ignore_tx and b.get("kind") == "tx")]

    manual = os.name == "nt" and not (
        os.environ.get("GNOS_LAUNCHER") and getattr(app, "_ui_kind", "") == "background")
    blockers = get_blockers() if manual else seal_for_stop(app, get_blockers)
    if blockers:
        has_tx = any(b.get("kind") == "tx" for b in blockers)
        return 409, {
            "ok": False,
            "blocked": True,
            "can_force": not has_tx,
            "blockers": blockers,
        }
    if os.name == "nt":
        if os.environ.get("GNOS_LAUNCHER") and getattr(app, "_ui_kind", "") == "background":
            # Der Windows-Starter (gnos-ng.exe) startet gnos neu: normal
            # beenden, __main__ verlaesst den Prozess dann mit Code 75.
            t = threading.Thread(target=_trigger_restart_async, args=(app,),
                                 name="gnos-setup-restart", daemon=True)
            t.start()
            return 200, {
                "ok": True,
                "restarting": True,
                "manual_restart": False,
            }
        return 200, {
            "ok": True,
            "restarting": False,
            "manual_restart": True,
        }
    t = threading.Thread(target=_trigger_restart_async, args=(app,),
                         name="gnos-setup-restart", daemon=True)
    t.start()
    return 200, {
        "ok": True,
        "restarting": True,
        "manual_restart": False,
    }
