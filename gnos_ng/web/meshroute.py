"""Web-Aufbereitung fuer das Mesh-Routing (Phase 1 und 2)."""

from __future__ import annotations

import re
from typing import Any

_CALL_RE = re.compile(r"^[A-Z0-9]{1,6}(-\d{1,2})?$")

_DEFAULT_STATS = {
    "hello_tx": 0,
    "hello_rx": 0,
    "ignored": 0,
    "mirror_ignored": 0,
    "neighbors": 0,
    "routes": 0,
}

_LIST_KEYS = ("ports", "neighbors", "routes", "down_links", "searches", "queue")


def _empty_state() -> dict[str, Any]:
    return {
        "enabled": False,
        "own_call": "",
        "ports": [],
        "neighbors": [],
        "routes": [],
        "down_links": [],
        "searches": [],
        "queue": [],
        "stats": dict(_DEFAULT_STATS),
    }


def get_state(app: Any) -> dict[str, Any]:
    """Liefert den Mesh-Routing-Schnappschuss der App oder einen sicheren Rueckfall."""
    snap_fn = getattr(app, "rmesh_snapshot", None)
    if not callable(snap_fn):
        return _empty_state()
    try:
        raw = snap_fn()
    except Exception:
        return _empty_state()
    if not isinstance(raw, dict):
        return _empty_state()

    out = _empty_state()
    out["enabled"] = bool(raw.get("enabled", False))
    own_call = raw.get("own_call", "")
    out["own_call"] = str(own_call) if own_call is not None else ""
    for key in _LIST_KEYS:
        val = raw.get(key)
        if not isinstance(val, (list, tuple)):
            out[key] = []
        elif key == "searches":
            out[key] = [item for item in val if isinstance(item, dict)]
        else:
            out[key] = list(val)
    raw_stats = raw.get("stats")
    if isinstance(raw_stats, dict):
        for skey, sdefault in _DEFAULT_STATS.items():
            val = raw_stats.get(skey, sdefault)
            try:
                out["stats"][skey] = int(val)
            except (TypeError, ValueError):
                out["stats"][skey] = sdefault
        for skey, sval in raw_stats.items():
            if isinstance(skey, str) and skey.startswith("dsr_") and isinstance(sval, int) and not isinstance(sval, bool):
                out["stats"][skey] = sval
    return out


def find(app: Any, call: Any) -> dict[str, Any]:
    """Startet oder prueft eine manuelle DSR-Routensuche fuer ein Zielrufzeichen."""
    if not isinstance(call, str):
        return {"ok": False, "error": "invalid"}
    norm = call.strip().upper()
    if not _CALL_RE.match(norm):
        return {"ok": False, "error": "invalid"}
    find_fn = getattr(app, "rmesh_find", None)
    if not callable(find_fn):
        return {"ok": False, "error": "unavailable"}
    try:
        res = find_fn(norm)
    except Exception:
        return {"ok": False, "error": "unavailable"}
    if not isinstance(res, dict):
        return {"ok": False, "error": "unavailable"}
    return {"ok": True, "result": res}


def kick(app: Any) -> dict[str, Any]:
    """HELLO jetzt senden und wartende Mails sofort neu bewerten lassen."""
    fn = getattr(app, "rmesh_kick", None)
    if not callable(fn):
        return {"ok": False, "error": "unavailable"}
    try:
        res = fn()
    except Exception:
        return {"ok": False, "error": "unavailable"}
    return res if isinstance(res, dict) else {"ok": False, "error": "unavailable"}
