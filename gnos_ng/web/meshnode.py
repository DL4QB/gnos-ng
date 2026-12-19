"""Web-UI-Hilfsfunktionen fuer den MeshCom-Knoten (Erreichbarkeit & EXTUDP-Setup).

Kommuniziert ueber HTTP (Webinterface des MeshCom-Knotens, z.B. Firmware 4.40a)
und prueft den UDP-Pfad auf Port 1799.  Ausschliesslich Python-Standardbibliothek.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import http.cookiejar
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from .. import meshcom as meshmod
from . import server as webserver


_RE_NODE_CALL = re.compile(
    r'id=["\']nodecall["\'][^>]*?value=["\']([^"\']*)["\']',
    re.IGNORECASE,
)
_RE_EXTUDP_IP = re.compile(
    r'name=["\']extudp["\'][^>]*?value=["\']([^"\']*)["\']'
    r'|id=["\']extudp["\'][^>]*?type=["\']text["\'][^>]*?value=["\']([^"\']*)["\']',
    re.IGNORECASE,
)
_RE_EXTUDP_SWITCH = re.compile(
    r'<input\b[^>]*type=["\']checkbox["\'][^>]*id=["\']extudp["\'][^>]*>',
    re.IGNORECASE,
)
_RE_FW = re.compile(
    r'<tr[^>]*>\s*<td[^>]*>\s*Firmware\s*</td>\s*<td[^>]*>(.*?)</td>',
    re.IGNORECASE | re.DOTALL,
)
_RE_INFO_CALL = re.compile(
    r'<tr[^>]*>\s*<td[^>]*>\s*Call\s*</td>\s*<td[^>]*>(.*?)</td>',
    re.IGNORECASE | re.DOTALL,
)
_RE_HOST = re.compile(r'^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$')


def valid_node_host(value: str) -> bool:
    """Prueft, ob *value* eine gueltige IPv4-Adresse oder ein Hostname ist."""
    host = (value or "").strip()
    if not host or any(ch.isspace() for ch in host):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return isinstance(ip, ipaddress.IPv4Address)
    except ValueError:
        return bool(_RE_HOST.match(host))


def detect_local_ip_for(node_ip: str, port: int = meshmod.DEFAULT_PORT) -> str:
    """Ermittelt die eigene Quell-IP-Adresse, ueber die *node_ip* erreicht wird."""
    host = (node_ip or "").strip()
    if host:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((host, int(port or meshmod.DEFAULT_PORT)))
                ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            pass
    return webserver.lan_address()


def _strip_tags(raw: str) -> str:
    text = re.sub(r'<br\s*/?>', ' ', raw or '', flags=re.IGNORECASE)
    text = re.sub(r'<[^>]+>', '', text)
    return " ".join(html.unescape(text).split())


def parse_setup_html(body: str) -> dict:
    """Parst ``/?page=setup`` des MeshCom-Webinterfaces."""
    text = body or ""
    needs_password = (
        'id="nodepassword"' in text
        or "id='nodepassword'" in text
        or 'name="nodepassword"' in text
    )
    node_call = ""
    m_call = _RE_NODE_CALL.search(text)
    if m_call:
        node_call = html.unescape(m_call.group(1)).strip().upper()

    extudp_ip = ""
    m_ip = _RE_EXTUDP_IP.search(text)
    if m_ip:
        extudp_ip = html.unescape((m_ip.group(1) or m_ip.group(2) or "")).strip()

    extudp_enabled: Optional[bool] = None
    m_sw = _RE_EXTUDP_SWITCH.search(text)
    if m_sw:
        tag = m_sw.group(0).lower()
        extudp_enabled = bool(re.search(r'\bchecked\b', tag))

    return {
        "needs_password": needs_password,
        "node_call": node_call,
        "extudp_ip": extudp_ip,
        "extudp_enabled": extudp_enabled,
    }


def parse_info_html(body: str) -> dict:
    """Parst ``/?page=info`` des MeshCom-Webinterfaces."""
    text = body or ""
    firmware = ""
    m_fw = _RE_FW.search(text)
    if m_fw:
        firmware = _strip_tags(m_fw.group(1))
    call = ""
    m_call = _RE_INFO_CALL.search(text)
    if m_call:
        call = _strip_tags(m_call.group(1)).upper()
    return {"firmware": firmware, "node_call": call}


class MeshNodeClient:
    """HTTP-Client fuer das Webinterface eines MeshCom-Knotens."""

    def __init__(self, node_ip: str, *, timeout: float = 3.0) -> None:
        self.node_ip = (node_ip or "").strip()
        self.timeout = float(timeout)
        self.base_url = f"http://{self.node_ip}"
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._jar)
        )

    def _request(self, path: str) -> tuple[int, str]:
        url = f"{self.base_url}{path}"
        req = urllib.request.Request(
            url,
            headers={
                "X-MC": "1",
                "User-Agent": "gnos-ng",
            },
        )
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                data = resp.read().decode("utf-8", errors="replace")
                return int(getattr(resp, "status", 200)), data
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            return int(exc.code), body

    @staticmethod
    def hmac_hex(password: str, nonce: str) -> str:
        return hmac.new(
            password.encode("utf-8"),
            nonce.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    @staticmethod
    def _parse_err(body: str) -> str:
        try:
            obj = json.loads(body or "{}")
            if isinstance(obj, dict):
                return str(obj.get("err", "")).strip()
        except Exception:
            pass
        return ""

    def login(self, password: str) -> tuple[bool, str]:
        """Meldet sich per HMAC-SHA256-Nonce am Knoten-Webinterface an."""
        if not password:
            return False, "badpw"
        status, body = self._request("/?loginnonce")
        if status != 200:
            err = self._parse_err(body)
            return False, err or f"http_{status}"
        nonce = (body or "").strip()
        if not nonce:
            return False, "no_nonce"
        digest = self.hmac_hex(password, nonce)
        l_status, l_body = self._request(
            f"/?login={urllib.parse.quote(nonce)}.{digest}"
        )
        if l_status == 200:
            return True, ""
        err = self._parse_err(l_body)
        return False, err or f"http_{l_status}"

    def _get_setup(self, password: str = "") -> tuple[dict, str]:
        status, body = self._request("/?page=setup")
        if status != 200:
            raise OSError(f"HTTP {status}")
        parsed = parse_setup_html(body)
        if parsed["needs_password"] and password:
            ok, err = self.login(password)
            if not ok:
                return parsed, err
            status2, body2 = self._request("/?page=setup")
            if status2 != 200:
                raise OSError(f"HTTP {status2}")
            parsed = parse_setup_html(body2)
        return parsed, ""

    def probe_http(self, password: str = "") -> dict:
        out = {
            "http_ok": False,
            "http_error": "",
            "firmware": "",
            "detected_call": "",
            "needs_password": False,
            "auth_error": "",
            "extudp_enabled": None,
            "extudp_ip": "",
        }
        try:
            i_status, i_body = self._request("/?page=info")
            if i_status == 200:
                out["http_ok"] = True
                info = parse_info_html(i_body)
                out["firmware"] = info["firmware"]
                out["detected_call"] = info["node_call"]
            setup, auth_err = self._get_setup(password)
            out["http_ok"] = True
            out["needs_password"] = bool(setup["needs_password"])
            out["auth_error"] = auth_err
            if setup["node_call"] and not out["detected_call"]:
                out["detected_call"] = setup["node_call"]
            out["extudp_enabled"] = setup["extudp_enabled"]
            out["extudp_ip"] = setup["extudp_ip"]
        except (OSError, urllib.error.URLError, TimeoutError, ValueError) as exc:
            out["http_error"] = str(exc)
        return out

    def set_param(self, param: str, value: str) -> tuple[bool, int, str]:
        q = urllib.parse.urlencode({param: value})
        status, body = self._request(f"/setparam/?{q}")
        if status != 200:
            return False, -1, f"HTTP {status}"
        try:
            obj = json.loads(body or "{}")
            rc = int(obj.get("returncode", -1))
        except Exception:
            return False, -1, "invalid_json"
        return rc == 0, rc, ""

    def reboot(self) -> bool:
        try:
            status, _ = self._request("/callfunction/?reboot=")
            return status == 200
        except (OSError, urllib.error.URLError, TimeoutError):
            # Knoten startet ggf. sofort neu bevor Antwort komplett ist
            return True

    def configure_extudp(
        self,
        extudp_ip: str,
        *,
        password: str = "",
        reboot: bool = True,
    ) -> dict:
        target = (extudp_ip or "").strip()
        if not valid_node_host(target):
            return {"ok": False, "error": "invalid_extudp_ip"}

        try:
            setup, auth_err = self._get_setup(password)
        except (OSError, urllib.error.URLError, TimeoutError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

        if auth_err:
            return {
                "ok": False,
                "error": auth_err,
                "needs_password": True,
                "throttled": auth_err == "throttled",
            }
        if setup["needs_password"]:
            return {"ok": False, "error": "password_required", "needs_password": True}

        ok_ip, rc_ip, err_ip = self.set_param("extudpip", target)
        if not ok_ip:
            return {
                "ok": False,
                "error": err_ip or f"setparam extudpip rc={rc_ip}",
                "extudpip_set": False,
            }

        ok_on, rc_on, err_on = self.set_param("extudp", "on")
        if not ok_on:
            return {
                "ok": False,
                "error": err_on or f"setparam extudp rc={rc_on}",
                "extudpip_set": True,
                "extudp_on": False,
            }

        rebooted = False
        if reboot:
            rebooted = self.reboot()

        return {
            "ok": True,
            "extudpip_set": True,
            "extudp_on": True,
            "rebooted": rebooted,
            "extudp_ip": target,
        }


def _udp_probe(app, node_ip: str, port: int = meshmod.DEFAULT_PORT) -> dict:
    """Prueft UDP-Pfad (Port 1799) und ob bereits Pakete vom Knoten ankommen."""
    gw = getattr(app, "meshcom", None)
    rx_count = 0
    last_rx_at = 0.0
    if gw is not None and getattr(gw, "node_ip", "") == node_ip:
        rx_count = int(getattr(gw, "rx_count", 0) or 0)
        last_rx_at = float(getattr(gw, "last_rx_at", 0.0) or 0.0)

    udp_route_ok = False
    udp_error = ""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(1.0)
            sock.connect((node_ip, int(port)))
            udp_route_ok = True
    except OSError as exc:
        udp_error = str(exc)

    return {
        "port": int(port),
        "udp_route_ok": udp_route_ok,
        "udp_error": udp_error,
        "rx_count": rx_count,
        "last_rx_at": last_rx_at,
    }


def node_status(app) -> dict:
    """Aktuelle MeshCom-Knoten-Konfiguration fuer die Einstellungsseite."""
    cfg = app.cfg
    gw = getattr(app, "meshcom", None)
    enabled = cfg.getbool("meshcom", "enabled", False)
    node_ip = (cfg.get("meshcom", "node_ip", "") or "").strip()
    node_call = (cfg.get("meshcom", "node_call", "") or "").strip().upper()
    port = cfg.getint("meshcom", "port", meshmod.DEFAULT_PORT)
    gnos_ip = detect_local_ip_for(node_ip, port)
    rx_count = int(getattr(gw, "rx_count", 0) or 0) if gw is not None else 0
    last_rx_at = float(getattr(gw, "last_rx_at", 0.0) or 0.0) if gw is not None else 0.0
    return {
        "enabled": enabled,
        "active": gw is not None,
        "node_call": node_call,
        "node_ip": node_ip,
        "port": port,
        "gnos_ip": gnos_ip,
        "rx_count": rx_count,
        "last_rx_at": last_rx_at,
    }


def probe_node(app, node_ip: str, node_call: str = "", password: str = "") -> dict:
    """Prueft Erreichbarkeit (HTTP + UDP 1799) und EXTUDP-Status eines Knotens."""
    ip = (node_ip or "").strip()
    call = (node_call or "").strip().upper()
    if not valid_node_host(ip):
        return {"ok": False, "error": "invalid_node_ip"}

    port = app.cfg.getint("meshcom", "port", meshmod.DEFAULT_PORT)
    gnos_ip = detect_local_ip_for(ip, port)
    udp = _udp_probe(app, ip, port)
    http_info = MeshNodeClient(ip).probe_http(password=password)

    extudp_enabled = http_info["extudp_enabled"]
    extudp_ip = http_info["extudp_ip"]
    extudp_match = (
        bool(http_info["http_ok"])
        and not http_info["needs_password"]
        and extudp_enabled is True
        and bool(gnos_ip)
        and extudp_ip == gnos_ip
    )
    call_mismatch = bool(
        call
        and http_info["detected_call"]
        and meshmod.norm_call(call) != meshmod.norm_call(http_info["detected_call"])
    )

    return {
        "ok": True,
        "node_ip": ip,
        "node_call": call,
        "gnos_ip": gnos_ip,
        "udp": udp,
        **http_info,
        "extudp_match": extudp_match,
        "call_mismatch": call_mismatch,
    }


def parse_udp_port(value) -> Optional[int]:
    """Prueft eine UDP-Portnummer (1..65535) oder liefert None."""
    if isinstance(value, bool):
        return None
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return port if 1 <= port <= 65535 else None


def save_meshcom_node(
    app,
    *,
    enabled: bool,
    node_call: str,
    node_ip: str,
    port: object = meshmod.DEFAULT_PORT,
    password: str = "",
) -> dict:
    """Speichert [meshcom] enabled/node_call/node_ip/port, startet Interface neu und prueft."""
    validation = validate_meshcom_node(
        enabled=enabled, node_call=node_call, node_ip=node_ip, port=port
    )
    if not validation.get("ok"):
        return validation
    call = (node_call or "").strip().upper()
    ip = (node_ip or "").strip()
    rx_port = parse_udp_port(port)
    assert rx_port is not None

    old_enabled = app.cfg.get("meshcom", "enabled", "no")
    old_call = app.cfg.get("meshcom", "node_call", "")
    old_ip = app.cfg.get("meshcom", "node_ip", "")
    old_port = app.cfg.get("meshcom", "port", str(meshmod.DEFAULT_PORT))

    with app.cfg.transaction():
        app.cfg.set("meshcom", "enabled", "yes" if enabled else "no")
        app.cfg.set("meshcom", "node_call", call)
        app.cfg.set("meshcom", "node_ip", ip)
        app.cfg.set("meshcom", "port", str(rx_port))
        app.cfg.save()
    app.reload_meshcom()

    bind_err = getattr(app, "_meshcom_bind_error", "")
    if bind_err:
        # Neuer Empfangsport konnte nicht gebunden werden -> alten Stand wiederherstellen
        with app.cfg.transaction():
            app.cfg.set("meshcom", "enabled", old_enabled)
            app.cfg.set("meshcom", "node_call", old_call)
            app.cfg.set("meshcom", "node_ip", old_ip)
            app.cfg.set("meshcom", "port", old_port)
            app.cfg.save()
        app.reload_meshcom()
        return {"ok": False, "error": f"UDP port {rx_port} not usable: {bind_err}"}

    probe = probe_node(app, ip, call, password=password) if ip else None
    gw = getattr(app, "meshcom", None)
    if gw is not None and probe and probe.get("http_ok"):
        gw.verified_reachable = True
    return {
        "ok": True,
        "saved": True,
        "immediate": True,
        "node": node_status(app),
        "probe": probe,
        "extudp_warning": bool(enabled and (not probe or not probe.get("extudp_match"))),
    }


def validate_meshcom_node(
    *, enabled: bool, node_call: str, node_ip: str, port: object = meshmod.DEFAULT_PORT
) -> dict:
    """Prueft MeshCom-Einstellungen ohne sie zu speichern oder den Knoten anzusprechen."""
    call = (node_call or "").strip().upper()
    ip = (node_ip or "").strip()
    if parse_udp_port(port) is None:
        return {"ok": False, "error": "invalid_port"}
    if enabled:
        if not call or not meshmod.valid_call(call):
            return {"ok": False, "error": "invalid_node_call"}
        if not valid_node_host(ip):
            return {"ok": False, "error": "invalid_node_ip"}
    else:
        if call and not meshmod.valid_call(call):
            return {"ok": False, "error": "invalid_node_call"}
        if ip and not valid_node_host(ip):
            return {"ok": False, "error": "invalid_node_ip"}
    return {"ok": True}


def configure_node_extudp(
    app,
    *,
    node_ip: str,
    extudp_ip: str = "",
    password: str = "",
    reboot: bool = True,
) -> dict:
    """Aktiviert EXTUDP auf dem Knoten, setzt Ziel-IP und startet optional neu."""
    ip = (node_ip or "").strip()
    if not valid_node_host(ip):
        return {"ok": False, "error": "invalid_node_ip"}
    port = app.cfg.getint("meshcom", "port", meshmod.DEFAULT_PORT)
    target = (extudp_ip or "").strip() or detect_local_ip_for(ip, port)
    if not valid_node_host(target):
        return {"ok": False, "error": "invalid_extudp_ip"}
    res = MeshNodeClient(ip).configure_extudp(
        target, password=password, reboot=reboot
    )
    gw = getattr(app, "meshcom", None)
    if res.get("ok") and gw is not None and getattr(gw, "node_ip", "") == ip:
        gw.verified_reachable = True
        if hasattr(app, "_mesh_stream_window"):
            win = app._mesh_stream_window()
            if win is not None:
                win.seq += 1
    return res
