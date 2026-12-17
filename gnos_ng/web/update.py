"""Web-Schnittstelle fuer das Selbst-Update (``app.updater``)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Optional

from .. import __version__

try:
    from ..updater.manager import UpdateStateError
except ImportError:
    class UpdateStateError(Exception):
        pass


def is_state_error(exc: Exception) -> bool:
    """True, wenn die Ausnahme ein UpdateStateError ist (auch bei Fake-Objekten)."""
    return isinstance(exc, UpdateStateError) or type(exc).__name__ == "UpdateStateError"


def _updater(app):
    return getattr(app, "updater", None)


def status_summary(app) -> Optional[dict]:
    """Kompakte Update-Information fuer /api/status oder None ohne Updater."""
    upd = _updater(app)
    if upd is None:
        return None
    st = upd.status() or {}
    avail = st.get("available")
    raw_res = st.get("result")
    result = None
    if isinstance(raw_res, dict):
        result = {
            "ok": bool(raw_res.get("ok")),
            "from": str(raw_res.get("from") or ""),
            "to": str(raw_res.get("to") or ""),
            "time": raw_res.get("time"),
        }
    return {
        "highlight": bool(st.get("highlight")),
        "state": str(st.get("state") or "idle"),
        "available": avail.get("version") if isinstance(avail, dict) else None,
        "failed": bool(isinstance(raw_res, dict) and raw_res.get("ok") is False),
        "result": result,
    }


_BOOT = int(time.time())     # Startzeit dieses Prozesses (Neustart-Erkennung im Browser)


def ping_payload(app) -> dict:
    """Minimal-Antwort fuer /api/ping ohne Anmeldung."""
    upd = _updater(app)
    upd_state = ""
    if upd is not None:
        st = upd.status() or {}
        upd_state = str(st.get("state") or "")
    return {
        "version": __version__,
        "update": upd_state,
        "boot": _BOOT,
    }


def update_status(app) -> Optional[dict]:
    """Voller Update-Status oder None, wenn kein Updater vorhanden ist."""
    upd = _updater(app)
    if upd is None:
        return None
    return upd.status()


def run_action(app, action: str, force: bool = False) -> Optional[dict]:
    """Fuehrt eine Update-Aktion aus und liefert den neuen Status."""
    upd = _updater(app)
    if upd is None:
        return None
    if action == "check":
        upd.check_now()
    elif action == "prepare":
        upd.prepare()
    elif action == "restart":
        upd.restart(force=bool(force))
    elif action == "cancel":
        upd.cancel()
    elif action == "dismiss":
        upd.dismiss()
    else:
        raise ValueError(f"unknown action: {action}")
    return upd.status()


def report_path(app) -> Optional[Path]:
    """Pfad zum Fehlerprotokoll-ZIP oder None, wenn nicht vorhanden."""
    upd = _updater(app)
    if upd is None:
        return None
    raw = upd.report_path()
    if not raw:
        return None
    p = Path(raw)
    if not p.is_file():
        return None
    return p
