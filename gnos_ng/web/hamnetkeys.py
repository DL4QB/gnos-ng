"""HAMNET-Schluessel in der Weboberflaeche (Betreiber 05.12.2026).

- Zentrale Station (Port mit ``modem = hamnet-server``): Zugaenge anlegen,
  Schluessel erneuern, entfernen.  Nur mit ``[web] hamnet_keys = yes``
  (bewusst nicht in den Setup-Vorlagen: nur fuer die CSL).  Der neue
  Schluessel steht nur in der Antwort auf das Anlegen/Erneuern.
- Station mit HAMNET-Client-Port: eigenen Schluessel eintragen; die Station
  meldet sich sofort neu an.

Schreibt ``allow``/``secrets`` bzw. ``secret`` in ``[port:<name>]`` der
gnos.ini (``Config.save`` erhaelt Kommentare) und uebernimmt die Werte ohne
Neustart.  Schluessel erscheinen nie in Log, Monitor oder Statusdaten.
"""

from __future__ import annotations

import re
import threading

from .. import hamnet
from ..config import is_valid_callsign

_LOCK = threading.Lock()
# Schluessel: druckbar, ohne Trennzeichen der secrets-Liste
_SECRET_RE = re.compile(r"^[!-~]{8,128}$")
_SECRET_BAD = set(",;:")

# Vorgabe-Ziel eines HAMNET-Clients (wie in den Setups), wenn noch kein
# [port:hamnet] in der INI steht und der Port im Web angelegt wird.
DEFAULT_CLIENT_HOST = "dl4qb.ikev2.hamnet.cloud"


def keys_enabled(app) -> bool:
    return app.cfg.getbool("web", "hamnet_keys", False)


def _ports(app, modem: str) -> list:
    return [p for p in getattr(app, "ports", {}).values()
            if getattr(p.cfg, "modem", "") == modem]


def server_port(app):
    """Port des HAMNET-Servers, wenn die Verwaltung freigeschaltet ist."""
    if not keys_enabled(app):
        return None
    ports = _ports(app, "hamnet-server")
    return ports[0] if ports else None


def has_server_port(app) -> bool:
    """True, wenn diese Station einen ``hamnet-server``-Port besitzt."""
    return bool(_ports(app, "hamnet-server"))


def client_port(app):
    ports = _ports(app, "hamnet")
    return ports[0] if ports else None


def _allow_list(port) -> list:
    """Erlaubte Grundrufzeichen in der Reihenfolge der INI."""
    out: list = []
    raw = str(port.cfg.allow or "").replace(";", ",").replace(" ", ",")
    for item in raw.split(","):
        base = item.strip().upper().split("-")[0]
        if base and base not in out:
            out.append(base)
    for base in hamnet.parse_secrets(port.cfg.secrets):
        if base not in out:
            out.append(base)
    return out


def _client_state(app, port) -> dict:
    """Zustand des HAMNET-Clients fuer die Karte in der Weboberflaeche.

    ``port`` ist der ``RadioPort`` oder ``None``, wenn noch kein
    ``[port:hamnet]`` existiert; dann wird das Vorgabe-Ziel angezeigt."""
    if port is None:
        return {"port": "", "host": DEFAULT_CLIENT_HOST,
                "kiss_port": hamnet.DEFAULT_PORT, "key_set": False,
                "state": "idle", "connected": False,
                "login": "", "error": ""}
    transport = port.transport
    try:
        connected = bool(transport and transport.is_connected())
    except Exception:
        connected = False
    key_set = bool((port.cfg.secret or "").strip())
    # Ein Schluessel ist optional; ohne Schluessel verbindet der Client
    # sofort (offener Server) und meldet sich ohne Key an.
    if port.hamnet_login == "refused":
        state = "refused"
    elif port.hamnet_login == "ok":
        state = "ok"
    elif connected:
        state = "connecting"
    else:
        state = "idle"
    return {"port": port.name, "host": port.cfg.host,
            "kiss_port": port.cfg.kiss_port, "key_set": key_set,
            "state": state, "connected": connected,
            # Ablehnung bleibt sichtbar (sie ist der Grund fuer die Trennung)
            "login": port.hamnet_login if (connected or port.hamnet_login == "refused") else "",
            "error": port.hamnet_error if port.hamnet_login == "refused" else ""}


def state(app) -> dict:
    data: dict = {"server": None, "client": None}
    port = server_port(app)
    if port is not None:
        keys = hamnet.parse_secrets(port.cfg.secrets)
        online: dict = {}
        transport = port.transport
        if transport is not None and hasattr(transport, "clients"):
            for c in transport.clients():
                if c.get("call"):
                    online.setdefault(c["call"], c.get("addr", ""))
        data["server"] = {"port": port.name,
                          "require_key": bool(getattr(port.cfg, "require_key", False)),
                          "stations": [
            {"call": base, "key": base in keys, "online": base in online,
             "addr": online.get(base, "")} for base in _allow_list(port)]}
    # Client-Karte: immer auf Stationen ohne hamnet-server-Port, ausser im
    # Profil meshcom (ohne Funk).  Auch wenn noch kein [port:hamnet] existiert.
    if not has_server_port(app) and not getattr(app, "simple_ui", False):
        data["client"] = _client_state(app, client_port(app))
    return data


def _save_port(app, port, **values) -> None:
    section = f"port:{port.name}"
    for key, value in values.items():
        app.cfg.set(section, key, value)
        setattr(port.cfg, key, value)
    app.cfg.save()


def _apply_server(app, port) -> None:
    transport = port.transport
    if transport is not None and hasattr(transport, "set_access"):
        transport.set_access(port.cfg.allow, port.cfg.secrets,
                             getattr(port.cfg, "require_key", False))


def _note(app, text: str) -> None:
    if getattr(app, "log", None):
        app.log.info("HAMNET: %s", text)
    try:
        app._log_monitor("SYS", None, error=f"HAMNET: {text}")
    except Exception:
        pass


def station_action(app, action: str, call: str) -> dict:
    """Zentrale Station: ``add``/``renew``/``remove`` fuer ein Rufzeichen."""
    port = server_port(app)
    if port is None:
        return {"ok": False, "error": "HAMNET key management is not enabled"}
    base = str(call or "").strip().upper().split("-")[0]
    if not is_valid_callsign(base, allow_mesh_ssid=False):
        return {"ok": False, "error": f"invalid callsign: {call!r}"[:80]}
    if action not in ("add", "renew", "remove"):
        return {"ok": False, "error": "unknown action"}
    with _LOCK:
        calls = _allow_list(port)
        keys = hamnet.parse_secrets(port.cfg.secrets)
        if action == "add" and base in keys:
            return {"ok": False, "error": f"{base} already has a key"}
        if action in ("renew", "remove") and base not in calls:
            return {"ok": False, "error": f"{base} is not on the list"}
        key = ""
        if action == "remove":
            calls.remove(base)
            keys.pop(base, None)
        else:
            key = hamnet.new_key()
            keys[base] = key
            if base not in calls:
                calls.append(base)
        _save_port(app, port, allow=", ".join(calls),
                   secrets=", ".join(f"{c}:{k}" for c, k in keys.items()))
        _apply_server(app, port)
        if action == "renew" and port.transport is not None and hasattr(port.transport, "drop_call"):
            port.transport.drop_call(base, "key renewed")
    words = {"add": "access for {} created (web)", "renew": "new key for {} (web)",
             "remove": "access for {} removed (web)"}
    _note(app, words[action].format(base))
    res = {"ok": True, "call": base}
    if key:
        res["key"] = key
    return res


def _create_client_port(app, secret: str) -> None:
    """``[port:hamnet]`` in der gnos.ini anlegen und in ``[ports] active``
    aufnehmen (Betreiber 05.12.2026).  Schreibt wie die uebrigen ``set``-
    Wege ueber ``Config.set``/``save``; Kommentare und Rechte (600) bleiben
    erhalten.  Wirksam wird der Port erst nach einem Neustart."""
    app.cfg.set("port:hamnet", "modem", "hamnet")
    app.cfg.set("port:hamnet", "host", DEFAULT_CLIENT_HOST)
    app.cfg.set("port:hamnet", "kiss_port", str(hamnet.DEFAULT_PORT))
    app.cfg.set("port:hamnet", "secret", secret)
    active_raw = (app.cfg.get("ports", "active", "") or "").strip()
    if active_raw:
        active = [n.strip().lower() for n in active_raw.split(",") if n.strip()]
    elif any(getattr(p, "modem", "") != "none" for p in app.cfg.ports()):
        # Kein [ports] active, aber ein bestehender Funkport: der Alt-Port
        # (hf) bleibt erhalten, hamnet kommt dazu (wie im Setup).
        active = ["hf"]
    else:
        active = []
    if "hamnet" not in active:
        active.append("hamnet")
    app.cfg.set("ports", "active", ", ".join(active))
    app.cfg.save()


def set_secret(app, secret: str) -> dict:
    """Station: eigenen Schluessel setzen (leer = entfernen), neu anmelden.

    Ohne ``[port:hamnet]`` wird der Port in der INI angelegt; die Antwort
    meldet dann ``restart_required: true``."""
    secret = str(secret or "").strip()
    if secret and (not _SECRET_RE.match(secret) or set(secret) & _SECRET_BAD):
        return {"ok": False, "error": "invalid key (8-128 characters, no spaces, , ; :)"}
    port = client_port(app)
    if port is None:
        if has_server_port(app):
            return {"ok": False, "error": "no HAMNET port"}
        if not secret:
            # Ohne Schluessel gibt es ohne Port nichts zu entfernen.
            return {"ok": True}
        with _LOCK:
            _create_client_port(app, secret)
        _note(app, "HAMNET port created, restart required (web)")
        return {"ok": True, "restart_required": True}
    with _LOCK:
        _save_port(app, port, secret=secret)
        port.set_hamnet_secret(secret)
    _note(app, "own key set (web)" if secret else "own key removed (web)")
    return {"ok": True}
