"""Web-API fuer das optionale APRS-Add-on.

Der Passcode wird nur in der Konfiguration gehalten und nie an das Frontend,
in Logs oder in Statusantworten gegeben.
"""

from __future__ import annotations

import ipaddress
import json
import math
import re
import socket
import urllib.error
import urllib.request

_BOOL_KEYS = ("enabled", "is_enabled", "is_tx_enabled", "kiss_enabled")
_TEXT_KEYS = ("callsign", "map_tiles", "is_host", "kiss_host", "is_filter")
_DEFAULT_TEXT = {
    "callsign": "",
    "map_tiles": "osm",
    "is_host": "euro.aprs2.net",
    "is_filter": "",
    "kiss_host": "",
}
_INT_LIMITS = {
    "is_port": (1, 65535, 14580),
    "kiss_port": (1, 65535, 8001),
    "packet_retention_days": (1, 365, 7),
    "station_retention_days": (1, 3650, 30),
}
_CALL_RE = re.compile(r"^[A-Z0-9]{3,6}(?:-(?:[1-9]|1[0-5]))?$")
_IGATE_CALL_RE = re.compile(r"^[A-Za-z0-9-]{1,16}$")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Umlenkungen beim lokalen iGate-Abruf nicht folgen."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def enabled(app) -> bool:
    return app.cfg.getbool("aprs", "enabled", False)


def _get(cfg, key: str) -> str:
    fallback = _DEFAULT_TEXT.get(key, "")
    if key in ("home_lat", "home_lon"):
        fallback = ""
    return (cfg.get("aprs", key, fallback) or "")


def _float(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _empty_status(cfg, enabled_flag: bool) -> dict:
    callsign = _get(cfg, "callsign").strip().upper() or cfg.local_call
    service_down = bool(enabled_flag)
    return {
        "enabled": enabled_flag,
        "callsign": callsign,
        "is": {
            "enabled": cfg.getbool("aprs", "is_enabled", False),
            "host": _get(cfg, "is_host"),
            "port": cfg.getint("aprs", "is_port", 14580),
            "filter": _get(cfg, "is_filter"),
            "state": "error" if service_down else "disabled",
            "verified": False,
            "server": "",
            "last_error": "service not running" if service_down else "",
            "last_rx_ts": 0.0,
            "rx_count": 0,
            "tx_count": 0,
        },
        "kiss": {
            "enabled": cfg.getbool("aprs", "kiss_enabled", False),
            "host": _get(cfg, "kiss_host"),
            "port": cfg.getint("aprs", "kiss_port", 8001),
            "state": "error" if service_down else "disabled",
            "last_error": "service not running" if service_down else "",
            "last_rx_ts": 0.0,
            "rx_count": 0,
        },
        "map_tiles": _get(cfg, "map_tiles") or "osm",
        "home_lat": _float(_get(cfg, "home_lat")),
        "home_lon": _float(_get(cfg, "home_lon")),
        "is_tx_enabled": False,
        "packet_count": 0,
        "station_count": 0,
        "rx_packets": 0,
        "rx_duplicates": 0,
        "parse_errors": 0,
    }


def status(app) -> dict:
    svc = getattr(app, "aprs_service", None)
    if svc is not None:
        try:
            return svc.status()
        except Exception:
            pass
    return _empty_status(app.cfg, enabled(app))


def status_summary(app) -> dict:
    """Kompakte Zusammenfassung ohne Datenbankzugriffe."""
    empty = {
        "enabled": False,
        "is_connected": False,
        "is_verified": False,
        "kiss_connected": False,
        "tx_enabled": False,
    }
    svc = getattr(app, "aprs_service", None)
    if svc is None:
        empty["enabled"] = enabled(app)
        return empty
    try:
        summary = getattr(svc, "summary", None)
        if callable(summary):
            data = summary()
        else:
            data = svc.status()
            data = {
                "enabled": data.get("enabled", False),
                "is_connected": data.get("is", {}).get("state") == "connected",
                "is_verified": bool(data.get("is", {}).get("verified")),
                "kiss_connected": data.get("kiss", {}).get("state") == "connected",
                "tx_enabled": bool(data.get("is_tx_enabled")),
            }
        return {key: bool(data.get(key, False)) for key in empty}
    except Exception:
        empty["enabled"] = enabled(app)
        return empty


def config_get(app) -> dict:
    cfg = app.cfg
    values = {}
    for key in _BOOL_KEYS:
        values[key] = cfg.getbool("aprs", key, False)
    for key in _TEXT_KEYS:
        values[key] = _get(cfg, key)
    for key, (_low, _high, default) in _INT_LIMITS.items():
        values[key] = cfg.getint("aprs", key, default)
    for key in ("home_lat", "home_lon"):
        values[key] = _float(_get(cfg, key))
    values["effective_callsign"] = (
        values["callsign"].strip().upper() or cfg.local_call)
    values["passcode_set"] = bool(cfg.get("aprs", "passcode", ""))
    return {"ok": True, "settings": values, "status": status(app)}


def _host_ok(value: str) -> bool:
    if not isinstance(value, str) or len(value) > 255:
        return False
    forbidden = "/?#@\\"
    for ch in value:
        if ord(ch) < 33 or ord(ch) == 127 or ch.isspace() or ch in forbidden:
            return False
    return True


def config_save(app, body: dict) -> dict:
    if not isinstance(body, dict):
        return {"ok": False, "errors": ["Invalid settings"]}
    cfg = app.cfg
    errors: list[str] = []
    changes: dict[str, str] = {}

    for key in _BOOL_KEYS:
        if key not in body:
            continue
        if not isinstance(body[key], bool):
            errors.append(f"Invalid {key}")
        else:
            changes[key] = "yes" if body[key] else "no"

    for key in _TEXT_KEYS:
        if key not in body:
            continue
        value = body[key]
        if not isinstance(value, str):
            errors.append(f"Invalid {key}")
            continue
        value = value.strip()
        if key == "callsign":
            value = value.upper()
            if value and not _CALL_RE.match(value):
                errors.append("Invalid callsign")
        elif key == "map_tiles":
            if value not in ("osm", "none"):
                errors.append("Invalid map_tiles")
        elif key.endswith("_host"):
            if value and not _host_ok(value):
                errors.append(f"Invalid {key}")
        elif key == "is_filter":
            if len(value) > 200 or any(
                    ord(ch) < 32 or ord(ch) == 127 for ch in value):
                errors.append("Invalid is_filter")
        changes[key] = value

    for key, (low, high, _default) in _INT_LIMITS.items():
        if key not in body:
            continue
        value = body[key]
        if isinstance(value, bool) or not re.fullmatch(r"[0-9]+", str(value)):
            errors.append(f"Invalid {key}")
            continue
        number = int(value)
        if not low <= number <= high:
            errors.append(f"Invalid {key}")
        else:
            changes[key] = str(number)

    if "home_lat" in body or "home_lon" in body:
        lat = body.get("home_lat", _get(cfg, "home_lat"))
        lon = body.get("home_lon", _get(cfg, "home_lon"))
        lat = "" if lat is None else str(lat).strip()
        lon = "" if lon is None else str(lon).strip()
        if not lat and not lon:
            changes.update(home_lat="", home_lon="")
        else:
            f_lat, f_lon = _float(lat), _float(lon)
            if f_lat is None or f_lon is None:
                errors.append("Invalid home coordinates")
            elif not (-90.0 <= f_lat <= 90.0 and -180.0 <= f_lon <= 180.0):
                errors.append("Invalid home coordinates")
            else:
                changes.update(home_lat=lat, home_lon=lon)

    passcode = body.get("passcode", "")
    clear = body.get("passcode_clear", False)
    if not isinstance(clear, bool):
        errors.append("Invalid passcode_clear")
    if not isinstance(passcode, str):
        errors.append("Invalid passcode")
    elif passcode:
        if not re.fullmatch(r"[0-9]{1,5}", passcode) or int(passcode) > 32767:
            errors.append("Invalid passcode")
        else:
            changes["passcode"] = passcode
    elif clear is True:
        changes["passcode"] = ""

    is_on = changes.get("is_enabled", cfg.getbool("aprs", "is_enabled", False)) == "yes"
    is_host = changes.get("is_host", _get(cfg, "is_host"))
    if is_on and not is_host:
        errors.append("Missing is_host")
    kiss_on = changes.get("kiss_enabled", cfg.getbool("aprs", "kiss_enabled", False)) == "yes"
    kiss_host = changes.get("kiss_host", _get(cfg, "kiss_host"))
    if kiss_on and not kiss_host:
        errors.append("Missing kiss_host")

    if errors:
        return {"ok": False, "errors": errors}

    try:
        with cfg.transaction():
            for key, value in changes.items():
                cfg.set("aprs", key, value)
            cfg.save()
    except OSError:
        return {"ok": False, "errors": ["Could not save APRS settings"]}

    reconfigure = getattr(app, "_aprs_reconfigure", None)
    if callable(reconfigure):
        try:
            reconfigure()
        except Exception:
            pass
    return {"ok": True, "settings": config_get(app)["settings"]}


def stations(app, since_hours: float = 24.0) -> dict:
    svc = getattr(app, "aprs_service", None)
    if svc is None:
        return {"ok": False, "error": "disabled"}
    try:
        hours = float(since_hours)
        if not math.isfinite(hours) or hours <= 0:
            raise ValueError()
    except (TypeError, ValueError):
        return {"ok": False, "error": "Invalid hours"}
    return {"ok": True, "items": svc.stations(since_hours=hours)}


def packets(app, limit: int = 100, offset: int = 0) -> dict:
    svc = getattr(app, "aprs_service", None)
    if svc is None:
        return {"ok": False, "error": "disabled"}
    try:
        limit = int(limit)
        offset = int(offset)
        if not 1 <= limit <= 500 or offset < 0:
            raise ValueError()
    except (TypeError, ValueError):
        return {"ok": False, "error": "Invalid pagination"}
    return {"ok": True, "items": svc.packets(limit=limit, offset=offset),
            "limit": limit, "offset": offset}


def send(app, body: dict) -> dict:
    svc = getattr(app, "aprs_service", None)
    if svc is None:
        return {"ok": False, "sent": [], "errors": ["APRS is disabled"]}
    if not isinstance(body, dict):
        return {"ok": False, "sent": [], "errors": ["Invalid message"]}
    if body.get("type") == "status":
        return svc.send_status(body.get("text", ""))
    if body.get("type") == "message":
        return svc.send_message(body.get("to", ""), body.get("text", ""))
    return {"ok": False, "sent": [], "errors": ["Invalid message type"]}


def _is_local_ip(address) -> bool:
    return not address.is_unspecified and (
        address.is_private or address.is_loopback or address.is_link_local)


def _resolve_local(host: str, port: int) -> bool:
    try:
        infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        raw = info[4][0]
        try:
            address = ipaddress.ip_address(raw.split("%", 1)[0])
        except ValueError:
            return False
        if not _is_local_ip(address):
            return False
    return True


def _fetch_igate_config(host: str):
    address = f"[{host}]" if ":" in host else host
    url = f"http://{address}/configuration.json"
    request = urllib.request.Request(url)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect())
    with opener.open(request, timeout=2) as response:
        data = json.loads(response.read(65537))
    return data if isinstance(data, dict) else None


def igate_check(app, body: dict) -> dict:
    body = body if isinstance(body, dict) else {}
    host = body.get("host") or _get(app.cfg, "kiss_host")
    port = body.get("port") or _get(app.cfg, "kiss_port")
    result = {
        "ok": False,
        "tcp": False,
        "host": host if isinstance(host, str) else "",
        "port": port,
        "igate": None,
        "error": "",
    }
    try:
        if not isinstance(host, str) or not host.strip():
            raise ValueError()
        host = host.strip()
        if not _host_ok(host):
            raise ValueError()
        if isinstance(port, bool) or not re.fullmatch(r"[0-9]+", str(port)):
            raise ValueError()
        port = int(port)
        if not 1 <= port <= 65535:
            raise ValueError()
    except (TypeError, ValueError):
        result["error"] = "invalid"
        return result
    result.update(host=host, port=port)

    # Nur lokale Ziele (iGate im eigenen Netz); keine beliebigen TCP-/HTTP-Ziele.
    if not _resolve_local(host, port):
        result["error"] = "not_local"
        return result

    try:
        with socket.create_connection((host, port), timeout=2):
            pass
    except OSError:
        result["error"] = "tcp_failed"
        return result
    result.update(ok=True, tcp=True)

    try:
        data = _fetch_igate_config(host)
        if not isinstance(data, dict):
            return result
        tnc = data.get("tnc") if isinstance(data.get("tnc"), dict) else {}
        lora = data.get("lora") if isinstance(data.get("lora"), dict) else {}
        digi = data.get("digi") if isinstance(data.get("digi"), dict) else {}

        def flag(source, key):
            value = source.get(key)
            return value if isinstance(value, bool) else None

        raw_protocol = tnc.get("kissProtocol")
        if isinstance(raw_protocol, bool):
            protocol = "KISS" if raw_protocol else "TNC2"
        elif raw_protocol in ("KISS", "TNC2"):
            protocol = raw_protocol
        else:
            protocol = None
        callsign = data.get("callsign")
        if not isinstance(callsign, str) or not _IGATE_CALL_RE.match(callsign):
            callsign = None
        eco = digi.get("ecoMode")
        eco_mode = eco if isinstance(eco, (bool, int)) else None
        result["igate"] = {
            "callsign": callsign,
            "tnc_enabled": flag(tnc, "enableServer"),
            "kiss_protocol": protocol,
            "accept_own": flag(tnc, "acceptOwn"),
            "bridge": flag(tnc, "aprsBridgeActive"),
            "tx_active": flag(lora, "txActive"),
            "rx_active": flag(lora, "rxActive"),
            "eco_mode": eco_mode,
        }
    except (OSError, ValueError, TypeError, UnicodeError,
            urllib.error.URLError):
        pass
    return result
