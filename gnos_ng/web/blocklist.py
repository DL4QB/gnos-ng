"""Rufzeichen-Sperrliste in der Weboberflaeche (nur zentrale Station).

Nur aktiv, wenn ``[meshcom] hub_mode = yes`` gesetzt ist.  Auf normalen
Stationen liefert ``state`` ``enabled = False`` und ``action`` lehnt
Aenderungen ab.  Es werden keine Schluessel oder Zugangsdaten ausgegeben.
"""

from __future__ import annotations

import threading

from .. import blocklist

_LOCK = threading.Lock()


def enabled(app) -> bool:
    """True, wenn diese Station im Hub-Modus laeuft."""
    fn = getattr(app, "hub_mode", None)
    return bool(fn()) if callable(fn) else False


def state(app) -> dict:
    """Aktueller Zustand der Sperrliste fuer die Weboberflaeche."""
    on = enabled(app)
    return {
        "enabled": on,
        "calls": blocklist.blocked(app.cfg) if on else [],
        "contact": blocklist.CONTACT,
        "notice": blocklist.BLOCK_NOTICE,
    }


def _note(app, text: str, tag: str) -> None:
    if getattr(app, "log", None):
        app.log.info("Blocklist: %s (web)", text)
    try:
        app._log_monitor("SYS", None, error=f"Blocklist: {text} (web)")
    except Exception:
        pass
    try:
        app.mail_status(f"Blocklist: {text} (web)", tag)
    except Exception:
        pass


def action(app, action: str, call: str) -> dict:
    """Rufzeichen sperren (``block``) oder freigeben (``unblock``)."""
    if not enabled(app):
        return {"ok": False, "error": "blocking is not enabled on this station"}
    if action not in ("block", "unblock"):
        return {"ok": False, "error": "unknown action"}
    with _LOCK:
        if action == "block":
            ok, err = blocklist.add_call(app.cfg, call)
            if not ok:
                return {"ok": False, "error": err}
            base = blocklist.normalize_call(call)
            blocklist.drop_sessions(app, base)
            msg = f"{base} blocked"
            tag = "warn"
        else:
            ok, err = blocklist.remove_call(app.cfg, call)
            if not ok:
                return {"ok": False, "error": err}
            base = blocklist.normalize_call(call)
            msg = f"{base} unblocked"
            tag = "ok"
        calls = blocklist.blocked(app.cfg)
    _note(app, msg, tag)
    return {
        "ok": True,
        "calls": calls,
        "call": base,
        "lines": [{"text": msg, "tag": "ok"}],
    }
